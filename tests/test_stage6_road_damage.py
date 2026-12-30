"""
Stage 6 unit tests: road-damage model, camera, temporal confirmation, incidents,
hotspots, evidence, perception worker and the admin-protected API.

No camera hardware, no model download and no network access is used. The camera
and detector are replaced with fakes.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.config import Settings
from app.database.connection import create_db_engine, create_session_factory, init_database
from app.database.models import IncidentObservation, RideSession, RoadHotspot, RoadIncident
from app.main import create_app
from app.services import hotspot_service, incident_service
from app.services.camera_service import CameraError, CameraService
from app.services.evidence_service import EvidenceStore
from app.services.incident_service import IncidentError, VehiclePosition
from app.services.observation_service import ConfirmedObservation, TemporalConfirmer
from app.services.perception_worker import PerceptionWorker
from app.services.road_damage_model import (
    EXPECTED_CLASS_NAMES,
    MIN_WEIGHTS_BYTES,
    Box,
    Detection,
    ModelError,
    RoadDamageDetector,
    RoadDamageModelManager,
    parse_detections,
)

ADMIN = "ADMIN-TOKEN-test-value"
POSITION = "POSITION-TOKEN-test-value"
T0 = datetime(2026, 12, 30, 10, 0, 0)


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "app_env": "testing",
        "database_path": tmp_path / "rd.db",
        "evidence_dir": tmp_path / "evidence",
        "road_damage_model_path": tmp_path / "models" / "pothole.pt",
        "log_level": "ERROR",
        "camera_capture_fps": 30,
        "camera_inference_every_n": 1,
        "camera_reconnect_attempts": 1,
        "camera_reconnect_delay_seconds": 0.01,
        "observation_min_frames": 3,
        "observation_window_seconds": 3.0,
        "observation_cooldown_seconds": 30,
        "incident_min_confidence": 0.35,
        "gps_max_accuracy_m": 50,
        "hotspot_radius_m": 100,
        "hotspot_min_reports": 2,
    }
    values.update(overrides)
    return Settings(**values)


def detection(cls="pothole", class_id=0, conf=0.6, x=10, y=10) -> Detection:
    return Detection(class_name=cls, class_id=class_id, confidence=conf, box=Box(x, y, x + 40, y + 40))


def observation(conf=0.6, cls="pothole") -> ConfirmedObservation:
    return ConfirmedObservation(
        class_name=cls, class_id=0, confidence=conf, box=(10, 10, 50, 50),
        first_seen=0.0, last_seen=0.3, frame_hits=3, model_id="SafeVixAI/pothole-detector-yolov8n", track_key=1,
    )


def position(lat=17.4400, lon=78.3490, acc=8.0, t=T0) -> VehiclePosition:
    return VehiclePosition(latitude=lat, longitude=lon, accuracy_m=acc, heading_deg=90.0, gps_time=t)


@pytest.fixture
def session_factory(tmp_path: Path):
    settings = make_settings(tmp_path)
    engine = create_db_engine(settings.database_path)
    init_database(engine)
    return create_session_factory(engine)


# ---------- model manager and detector ----------


def test_download_failure_is_reported_and_leaves_no_file(tmp_path: Path) -> None:
    def failing(*_args):
        raise OSError("network unreachable")

    manager = RoadDamageModelManager(make_settings(tmp_path), downloader=failing)
    with pytest.raises(ModelError) as exc:
        manager.ensure_weights()
    assert "could not be downloaded" in str(exc.value)
    assert not (tmp_path / "models" / "pothole.pt").exists()


def test_existing_weights_are_not_downloaded_again(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.road_damage_model_path.parent.mkdir(parents=True)
    settings.road_damage_model_path.write_bytes(b"x" * (MIN_WEIGHTS_BYTES + 10))
    calls = []
    manager = RoadDamageModelManager(settings, downloader=lambda *a: calls.append(a))
    assert manager.ensure_weights() == settings.road_damage_model_path
    assert calls == []


def test_tiny_file_is_treated_as_invalid_and_replaced(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.road_damage_model_path.parent.mkdir(parents=True)
    settings.road_damage_model_path.write_bytes(b"x")
    downloaded = tmp_path / "cache" / "pothole.pt"
    downloaded.parent.mkdir()
    downloaded.write_bytes(b"y" * (MIN_WEIGHTS_BYTES + 5))
    manager = RoadDamageModelManager(settings, downloader=lambda *a: str(downloaded))
    manager.ensure_weights()
    assert settings.road_damage_model_path.stat().st_size >= MIN_WEIGHTS_BYTES


def test_disabled_detector_reports_disabled_without_loading(tmp_path: Path) -> None:
    detector = RoadDamageDetector(make_settings(tmp_path, road_damage_enabled=False))
    assert detector.load().status == "disabled"


def test_load_failure_is_reported_not_raised(tmp_path: Path) -> None:
    def failing(*_args):
        raise OSError("no route")

    settings = make_settings(tmp_path)
    detector = RoadDamageDetector(settings, manager=RoadDamageModelManager(settings, downloader=failing))
    state = detector.load()
    assert state.status == "error"
    assert "could not be downloaded" in state.message


def test_class_mismatch_marks_model_unavailable(tmp_path: Path, monkeypatch) -> None:
    import app.services.road_damage_model as rdm

    settings = make_settings(tmp_path)
    settings.road_damage_model_path.parent.mkdir(parents=True)
    settings.road_damage_model_path.write_bytes(b"x" * (MIN_WEIGHTS_BYTES + 1))

    class WrongModel:
        names = {0: "car", 1: "truck"}

    monkeypatch.setattr(rdm, "_load_yolo", lambda _w: WrongModel())
    detector = RoadDamageDetector(settings)
    state = detector.load()
    assert state.status == "error"
    assert "do not match" in state.message
    with pytest.raises(ModelError):
        detector.detect(np.zeros((4, 4, 3), np.uint8))


def test_correct_class_mapping_loads(tmp_path: Path, monkeypatch) -> None:
    import app.services.road_damage_model as rdm

    settings = make_settings(tmp_path)
    settings.road_damage_model_path.parent.mkdir(parents=True)
    settings.road_damage_model_path.write_bytes(b"x" * (MIN_WEIGHTS_BYTES + 1))

    class GoodModel:
        names = {0: "pothole", 1: "crack", 2: "manhole"}

        def predict(self, *a, **k):
            return []

    monkeypatch.setattr(rdm, "_load_yolo", lambda _w: GoodModel())
    detector = RoadDamageDetector(settings)
    assert detector.load().status == "ready"
    assert detector.state.class_names == EXPECTED_CLASS_NAMES


def test_inference_exception_is_contained(tmp_path: Path, monkeypatch) -> None:
    import app.services.road_damage_model as rdm

    settings = make_settings(tmp_path)
    settings.road_damage_model_path.parent.mkdir(parents=True)
    settings.road_damage_model_path.write_bytes(b"x" * (MIN_WEIGHTS_BYTES + 1))

    class Exploding:
        names = EXPECTED_CLASS_NAMES

        def predict(self, *a, **k):
            raise RuntimeError("boom")

    monkeypatch.setattr(rdm, "_load_yolo", lambda _w: Exploding())
    detector = RoadDamageDetector(settings)
    detector.load()
    with pytest.raises(ModelError) as exc:
        detector.detect(np.zeros((4, 4, 3), np.uint8))
    assert "boom" not in str(exc.value)


class _Tensor:
    def __init__(self, values):
        self._values = values

    def tolist(self):
        return self._values


class _Boxes:
    def __init__(self, cls, conf, xyxy):
        self.cls = _Tensor(cls)
        self.conf = _Tensor(conf)
        self.xyxy = _Tensor(xyxy)


class _Result:
    def __init__(self, boxes):
        self.boxes = boxes


def test_parse_keeps_only_mapped_confident_valid_boxes() -> None:
    boxes = _Boxes(
        cls=[0.0, 2.0, 7.0, 1.0, 0.0],
        conf=[0.9, 0.2, 0.99, 0.5, 0.8],
        xyxy=[[1, 1, 10, 10], [1, 1, 5, 5], [1, 1, 4, 4], [5, 5, 5, 9], [0, 0, float("nan"), 3]],
    )
    out = parse_detections([_Result(boxes)], EXPECTED_CLASS_NAMES, 0.35)
    assert [(d.class_name, d.confidence) for d in out] == [("pothole", 0.9)]


def test_parse_drops_unknown_class_ids_rather_than_guessing() -> None:
    boxes = _Boxes(cls=[9.0], conf=[0.99], xyxy=[[0, 0, 10, 10]])
    assert parse_detections([_Result(boxes)], EXPECTED_CLASS_NAMES, 0.1) == []


# ---------- camera ----------


class FakeSource:
    def __init__(self, fail_after=None, fail_open=False):
        self.n = 0
        self.fail_after = fail_after
        self.fail_open = fail_open
        self.closed = False

    def open(self):
        if self.fail_open:
            raise RuntimeError("no device")

    def read(self):
        self.n += 1
        if self.fail_after is not None and self.n > self.fail_after:
            return None
        return np.zeros((8, 8, 3), np.uint8)

    def close(self):
        self.closed = True


def _camera(tmp_path: Path, factory) -> CameraService:
    return CameraService(make_settings(tmp_path), source_factory=factory, sleep=lambda t: time.sleep(min(t, 0.005)))


def test_camera_captures_and_stop_releases_device(tmp_path: Path) -> None:
    sources = []

    def factory():
        s = FakeSource()
        sources.append(s)
        return s

    cam = _camera(tmp_path, factory)
    cam.start()
    time.sleep(0.2)
    assert cam.status()["frames_captured"] > 0
    cam.stop()
    assert cam.status()["status"] == "stopped"
    assert sources[0].closed


def test_camera_open_failure_raises_clear_error(tmp_path: Path) -> None:
    cam = _camera(tmp_path, lambda: FakeSource(fail_open=True))
    with pytest.raises(CameraError) as exc:
        cam.start()
    assert "could not be opened" in str(exc.value)
    assert cam.status()["status"] == "error"


def test_camera_disconnect_has_bounded_reconnects(tmp_path: Path) -> None:
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        return FakeSource(fail_after=2) if calls["n"] == 1 else FakeSource(fail_open=True)

    cam = _camera(tmp_path, factory)
    cam.start()
    time.sleep(0.6)
    status = cam.status()
    cam.stop()
    assert status["status"] == "disconnected"
    assert status["reconnect_attempts"] == 1  # camera_reconnect_attempts=1 in tests


def test_camera_reconnects_after_disconnect(tmp_path: Path) -> None:
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        return FakeSource(fail_after=2) if calls["n"] == 1 else FakeSource()

    cam = _camera(tmp_path, factory)
    cam.start()
    time.sleep(0.6)
    status = cam.status()
    cam.stop()
    assert status["status"] == "running"
    assert status["frames_captured"] > 2


# ---------- temporal confirmation ----------


def _confirmer() -> TemporalConfirmer:
    return TemporalConfirmer(model_id="m", min_frames=3, window_seconds=3.0, match_px=80, cooldown_seconds=30)


def test_twenty_frames_of_one_hazard_give_one_observation() -> None:
    c = _confirmer()
    out = []
    for i in range(20):
        out += c.update([detection(conf=0.5 + i * 0.01)], now=i * 0.1)
    assert len(out) == 1


def test_one_frame_flicker_is_not_confirmed() -> None:
    c = _confirmer()
    out = c.update([detection()], now=0.0)
    for t in range(1, 10):
        out += c.update([], now=t * 0.1)
    assert out == []


def test_cooldown_suppresses_immediate_repeat() -> None:
    c = _confirmer()
    out = []
    for i in range(4):
        out += c.update([detection()], now=i * 0.1)
    for i in range(4):
        out += c.update([detection()], now=0.5 + i * 0.1)
    assert len(out) == 1


def test_separate_hazards_and_types_are_not_merged() -> None:
    c = _confirmer()
    out = []
    for i in range(4):
        out += c.update(
            [detection(x=100, y=100), detection(x=500, y=300), detection("crack", 1, x=100, y=100)],
            now=i * 0.1,
        )
    assert sorted(o.class_name for o in out) == ["crack", "pothole", "pothole"]


def test_best_confidence_is_kept_from_the_track() -> None:
    c = _confirmer()
    out = []
    for conf in (0.4, 0.8, 0.5):
        out += c.update([detection(conf=conf)], now=len(out) * 0.1 + conf)
    assert out and out[0].confidence == pytest.approx(0.8)


# ---------- GPS validation ----------


def test_gps_rules_reject_missing_poor_stale_and_invalid() -> None:
    s = make_settings(Path("/tmp"))
    now = T0
    assert incident_service.evaluate_position(None, s, now)
    assert incident_service.evaluate_position(position(acc=None), s, now)
    assert incident_service.evaluate_position(position(acc=200), s, now)
    assert incident_service.evaluate_position(position(t=now - timedelta(hours=1)), s, now)
    assert incident_service.evaluate_position(position(lat=123), s, now)
    assert incident_service.evaluate_position(position(acc=8), s, now) is None


# ---------- incidents ----------


def _ride(db, sid: str) -> int:
    row = RideSession(session_identifier=sid, status="completed", start_time=T0, end_time=T0 + timedelta(minutes=5))
    db.add(row)
    db.flush()
    return row.id


def test_new_observation_creates_unverified_incident(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    with session_factory() as db:
        r = incident_service.record_observation(db, s, observation(), position(), None, None, now=T0)
        db.commit()
        inc = db.get(RoadIncident, r.incident_id)
        assert r.created
        assert inc.verification_status == "ACTIVE_UNVERIFIED"
        assert inc.localization_method == "vehicle_position_only"
        assert inc.incident_type == "POTHOLE"


def test_repeat_from_same_ride_is_attached_not_independent(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    with session_factory() as db:
        rid = _ride(db, "same-ride")
        first = incident_service.record_observation(db, s, observation(), position(t=T0), rid, None, now=T0)
        db.commit()
        second = incident_service.record_observation(
            db, s, observation(0.7), position(lat=17.44003, t=T0 + timedelta(minutes=2)), rid, None,
            now=T0 + timedelta(minutes=2),
        )
        db.commit()
        assert second.incident_id == first.incident_id and not second.created
        assert not second.independent
        assert incident_service.independent_report_count(db, first.incident_id) == 1


def test_second_ride_is_independent_evidence(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    with session_factory() as db:
        a = _ride(db, "ride-a")
        b = _ride(db, "ride-b")
        first = incident_service.record_observation(db, s, observation(), position(t=T0), a, None, now=T0)
        db.commit()
        other = incident_service.record_observation(
            db, s, observation(), position(lat=17.44002, t=T0 + timedelta(minutes=10)), b, None,
            now=T0 + timedelta(minutes=10),
        )
        db.commit()
        assert other.incident_id == first.incident_id and other.independent
        assert incident_service.independent_report_count(db, first.incident_id) == 2


def test_far_away_observation_creates_new_incident(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    with session_factory() as db:
        a = incident_service.record_observation(db, s, observation(), position(), None, None, now=T0)
        db.commit()
        b = incident_service.record_observation(db, s, observation(), position(lat=17.46), None, None, now=T0)
        db.commit()
        assert b.incident_id != a.incident_id


def test_rejected_inputs_write_nothing(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    with session_factory() as db:
        with pytest.raises(IncidentError):
            incident_service.record_observation(db, s, observation(conf=0.1), position(), None, None, now=T0)
        with pytest.raises(IncidentError):
            incident_service.record_observation(db, s, observation(cls="car"), position(), None, None, now=T0)
        with pytest.raises(IncidentError):
            incident_service.record_observation(db, s, observation(), position(acc=None), None, None, now=T0)
        db.rollback()
        assert db.query(RoadIncident).count() == 0


def test_status_update_rejects_unknown_values(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    with session_factory() as db:
        r = incident_service.record_observation(db, s, observation(), position(), None, None, now=T0)
        db.commit()
        with pytest.raises(IncidentError):
            incident_service.set_status(db, r.incident_id, "BOGUS")
        with pytest.raises(LookupError):
            incident_service.set_status(db, 99999, "VERIFIED")
        incident_service.set_status(db, r.incident_id, "VERIFIED")
        db.commit()
        assert db.get(RoadIncident, r.incident_id).verification_status == "VERIFIED"


# ---------- hotspots ----------


def test_severity_buckets_are_documented_thresholds() -> None:
    assert [hotspot_service.severity_for(n) for n in (0, 2, 3, 5, 6, 10)] == ["LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH", "HIGH"]


def test_hotspot_needs_independent_reports_and_never_auto_verifies(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    with session_factory() as db:
        r1 = _ride(db, "h1")
        r2 = _ride(db, "h2")
        one_ride = _ride(db, "h3")
        a = RoadIncident(incident_type="POTHOLE", confidence=0.6, latitude=17.44, longitude=78.349,
                         verification_status="ACTIVE_UNVERIFIED", observation_count=0,
                         first_observed_at=T0, last_observed_at=T0, model_name="m")
        b = RoadIncident(incident_type="POTHOLE", confidence=0.6, latitude=17.44027, longitude=78.349,
                         verification_status="ACTIVE_UNVERIFIED", observation_count=0,
                         first_observed_at=T0, last_observed_at=T0, model_name="m")
        lone = RoadIncident(incident_type="POTHOLE", confidence=0.6, latitude=17.5, longitude=78.4,
                            verification_status="ACTIVE_UNVERIFIED", observation_count=0,
                            first_observed_at=T0, last_observed_at=T0, model_name="m")
        db.add_all([a, b, lone])
        db.flush()
        db.add_all([
            IncidentObservation(incident_id=a.id, latitude=a.latitude, longitude=a.longitude, confidence=0.6,
                                frame_hits=3, gps_time=T0, observed_at=T0, camera_id="c", ride_session_id=r1),
            IncidentObservation(incident_id=b.id, latitude=b.latitude, longitude=b.longitude, confidence=0.6,
                                frame_hits=3, gps_time=T0, observed_at=T0, camera_id="c", ride_session_id=r2),
        ])
        for _ in range(5):
            db.add(IncidentObservation(incident_id=lone.id, latitude=17.5, longitude=78.4, confidence=0.6,
                                       frame_hits=3, gps_time=T0, observed_at=T0, camera_id="c", ride_session_id=one_ride))
        db.commit()

        out = hotspot_service.rebuild_hotspots(db, s)
        db.commit()
        assert len(out) == 1
        assert out[0].independent_report_count == 2
        assert out[0].verification_status == "ACTIVE_UNVERIFIED"
        assert all(h.latitude != 17.5 for h in out), "one ride's repeats must not form a hotspot"

        a.verification_status = "VERIFIED"
        db.commit()
        out2 = hotspot_service.rebuild_hotspots(db, s)
        db.commit()
        assert out2[0].verification_status == "VERIFIED"


def test_hotspots_keep_types_separate(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    with session_factory() as db:
        for typ in ("POTHOLE", "CRACK"):
            for lat, sid in ((17.44, "t1"), (17.44002, "t2")):
                inc = RoadIncident(incident_type=typ, confidence=0.6, latitude=lat, longitude=78.349,
                                   verification_status="ACTIVE_UNVERIFIED", observation_count=0,
                                   first_observed_at=T0, last_observed_at=T0, model_name="m")
                db.add(inc)
                db.flush()
                db.add(IncidentObservation(incident_id=inc.id, latitude=lat, longitude=78.349, confidence=0.6,
                                           frame_hits=3, gps_time=T0, observed_at=T0, camera_id="c",
                                           ride_session_id=_ride(db, f"{typ}-{sid}")))
        db.commit()
        out = hotspot_service.rebuild_hotspots(db, s)
        db.commit()
        assert sorted(h.incident_type for h in out) == ["CRACK", "POTHOLE"]


# ---------- evidence ----------


def test_evidence_names_are_unique_and_retention_is_capped(tmp_path: Path) -> None:
    s = make_settings(tmp_path, evidence_max_files=3)
    store = EvidenceStore(s)
    img = np.zeros((16, 16, 3), np.uint8)
    names = [store.save(img) for _ in range(5)]
    assert len(set(names)) == 5
    kept = sorted(p.name for p in s.evidence_dir.iterdir())
    assert len(kept) == 3
    assert names[-1] in kept


def test_evidence_refuses_path_like_names(tmp_path: Path) -> None:
    store = EvidenceStore(make_settings(tmp_path))
    for bad in ("../secret.jpg", "a.jpg", "", "../../etc/passwd"):
        assert store.resolve(bad) is None


# ---------- perception worker (end to end, faked hardware and model) ----------


class _FakeDetector:
    def detect(self, frame):
        return [detection()]


def _worker(tmp_path: Path, session_factory, settings: Settings) -> tuple[PerceptionWorker, CameraService]:
    cam = CameraService(settings, source_factory=lambda: FakeSource(), sleep=lambda t: time.sleep(min(t, 0.005)))
    worker = PerceptionWorker(
        settings=settings,
        camera=cam,
        detector=_FakeDetector(),
        session_factory=session_factory,
        evidence=EvidenceStore(settings),
        confirmer=TemporalConfirmer.from_settings(settings),
    )
    return worker, cam


def test_stable_pothole_records_one_incident_with_evidence(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    worker, cam = _worker(tmp_path, session_factory, s)
    worker.set_position(position(t=datetime.utcnow()), None)
    cam.start()
    worker.start()
    time.sleep(0.8)
    worker.stop()
    cam.stop()
    stats = worker.snapshot_stats()
    assert stats.observations_confirmed == 1
    assert stats.incidents_recorded == 1
    with session_factory() as db:
        assert db.query(RoadIncident).count() == 1


def test_missing_or_stale_gps_records_nothing(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    worker, cam = _worker(tmp_path, session_factory, s)
    worker.set_position(None, None)
    cam.start()
    worker.start()
    time.sleep(0.8)
    worker.stop()
    cam.stop()
    assert worker.snapshot_stats().incidents_recorded == 0
    with session_factory() as db:
        assert db.query(RoadIncident).count() == 0


def test_worker_stops_cleanly(tmp_path, session_factory) -> None:
    s = make_settings(tmp_path)
    worker, cam = _worker(tmp_path, session_factory, s)
    cam.start()
    worker.start()
    time.sleep(0.2)
    worker.stop()
    cam.stop()
    assert not worker.is_running
    assert cam.status()["status"] == "stopped"


# ---------- API: admin protection and validation ----------


def _client(tmp_path: Path, token: str | None, position_token: str | None = POSITION) -> TestClient:
    settings = make_settings(
        tmp_path,
        admin_api_token=token,
        vehicle_position_token=position_token,
        camera_enabled=True,
        road_damage_enabled=True,
    )
    return TestClient(create_app(settings))


def test_admin_endpoints_refuse_everything_when_no_token_configured(tmp_path: Path) -> None:
    with _client(tmp_path, token=None) as c:
        assert c.post("/api/road-damage/camera/start", headers={"Authorization": "Bearer x"}).status_code == 503
        assert c.post("/api/road-damage/camera/stop").status_code == 503


def test_admin_endpoints_reject_missing_and_wrong_token(tmp_path: Path) -> None:
    with _client(tmp_path, token=ADMIN) as c:
        assert c.post("/api/road-damage/camera/stop").status_code == 401
        assert c.post("/api/road-damage/camera/stop", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_admin_token_accepted_for_camera_stop(tmp_path: Path) -> None:
    with _client(tmp_path, token=ADMIN) as c:
        r = c.post("/api/road-damage/camera/stop", headers={"Authorization": f"Bearer {ADMIN}"})
        assert r.status_code == 200


def test_verification_is_admin_only_and_validated(tmp_path: Path) -> None:
    with _client(tmp_path, token=ADMIN) as c:
        body = {"verification_status": "VERIFIED"}
        assert c.put("/api/road-damage/incidents/1/verification", json=body).status_code == 401
        auth = {"Authorization": f"Bearer {ADMIN}"}
        assert c.put("/api/road-damage/incidents/1/verification", json={"verification_status": "BOGUS"}, headers=auth).status_code == 422
        assert c.put("/api/road-damage/incidents/999/verification", json=body, headers=auth).status_code == 404


def test_position_token_cannot_control_camera_or_verify(tmp_path: Path) -> None:
    with _client(tmp_path, token=ADMIN) as c:
        pos_auth = {"Authorization": f"Bearer {POSITION}"}
        assert c.post("/api/road-damage/camera/start", headers=pos_auth).status_code == 401
        assert c.put("/api/road-damage/incidents/1/verification", json={"verification_status": "VERIFIED"}, headers=pos_auth).status_code == 401


def test_admin_token_cannot_post_vehicle_position(tmp_path: Path) -> None:
    payload = {"latitude": 17.44, "longitude": 78.349, "accuracy_m": 8, "gps_time": "2026-12-30T09:00:00Z"}
    with _client(tmp_path, token=ADMIN) as c:
        assert c.put("/api/road-damage/vehicle-position", json=payload, headers={"Authorization": f"Bearer {ADMIN}"}).status_code == 401


def test_position_endpoint_accepts_only_valid_coordinates(tmp_path: Path) -> None:
    auth = {"Authorization": f"Bearer {POSITION}"}
    good = {"latitude": 17.44, "longitude": 78.349, "accuracy_m": 8, "gps_time": "2026-12-30T09:00:00Z"}
    with _client(tmp_path, token=ADMIN) as c:
        assert c.put("/api/road-damage/vehicle-position", json=good, headers=auth).status_code == 204
        assert c.put("/api/road-damage/vehicle-position", json=dict(good, latitude=123), headers=auth).status_code == 422


def test_public_endpoints_are_read_only_and_leak_no_paths(tmp_path: Path) -> None:
    with _client(tmp_path, token=ADMIN) as c:
        assert c.get("/api/road-damage/camera").status_code == 200
        assert c.get("/api/road-damage/model").status_code == 200
        incidents = c.get("/api/road-damage/incidents")
        assert incidents.status_code == 200
        assert str(tmp_path) not in incidents.text
        assert c.get("/api/road-damage/incidents/0").status_code == 422
        assert c.get("/api/road-damage/incidents/999").status_code == 404
        assert c.get("/api/road-damage/incidents?incident_type=ALIEN").status_code == 422
        assert c.get("/api/road-damage/incidents?limit=0").status_code == 422
        assert c.get("/api/road-damage/hotspots").status_code == 200


def test_camera_start_is_refused_when_camera_disabled(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, admin_api_token=ADMIN, camera_enabled=False)
    with TestClient(create_app(settings)) as c:
        r = c.post("/api/road-damage/camera/start", headers={"Authorization": f"Bearer {ADMIN}"})
        assert r.status_code == 409
