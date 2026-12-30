"""Tests for 2-second phone detection reports, evidence upload, and read-only hotspots."""

from __future__ import annotations

import base64
from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np
from fastapi.testclient import TestClient

from app.config import Settings
from app.database.models import IncidentObservation, RoadHotspot
from app.main import create_app
from app.services.evidence_service import EvidenceStore

REPORT_TOKEN = "test-phone-report-token"


def _jpeg_b64() -> str:
    img = np.zeros((32, 32, 3), dtype=np.uint8)
    img[8:24, 8:24] = (40, 120, 200)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    assert ok
    return base64.b64encode(buf.tobytes()).decode("ascii")


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        _env_file=None,
        app_env="testing",
        database_path=tmp_path / "phone.db",
        evidence_dir=tmp_path / "evidence",
        report_token=REPORT_TOKEN,
        gps_max_accuracy_m=50,
        vehicle_position_max_age_seconds=10,
        incident_min_confidence=0.35,
        hotspot_radius_m=100,
        hotspot_min_reports=2,
        log_level="WARNING",
    )
    values.update(overrides)
    return Settings(**values)


def _payload(**overrides) -> dict:
    data = {
        "class_name": "pothole",
        "confidence": 0.72,
        "latitude": 17.4401,
        "longitude": 78.3489,
        "accuracy_m": 8.0,
        "fix_age_s": 1.2,
        "photo_base64": _jpeg_b64(),
        "frame_hits": 2,
    }
    data.update(overrides)
    return data


def test_phone_report_disabled_without_token(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path, report_token=""))) as c:
        res = c.post("/api/road-damage/phone-reports", json=_payload())
        assert res.status_code == 503


def test_phone_report_rejects_bad_token(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as c:
        res = c.post("/api/road-damage/phone-reports", json=_payload(), headers={"X-Report-Token": "wrong"})
        assert res.status_code == 401


def test_phone_report_stores_incident_and_evidence_with_phone_camera_id(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    app = create_app(s)
    with TestClient(app) as c:
        ride = c.post("/api/rides/start").json()
        res = c.post(
            "/api/road-damage/phone-reports",
            json=_payload(ride_session_id=ride["id"]),
            headers={"X-Report-Token": REPORT_TOKEN},
        )
        assert res.status_code == 201
        body = res.json()
        assert body["created"] is True
        assert body["status"] == "ACTIVE_UNVERIFIED"
        assert body["has_evidence"] is True

        with app.state.session_factory() as db:
            obs = db.get(IncidentObservation, body["observation_id"])
            assert obs is not None
            assert obs.camera_id == "phone-onnx"
            assert obs.ride_session_id == ride["id"]
            assert obs.frame_hits == 2
            assert (s.evidence_dir / obs.evidence_filename).is_file()


def test_phone_report_rejects_corrupt_jpeg_without_saving_file(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    with TestClient(create_app(s)) as c:
        fake_jpeg = base64.b64encode(b"\xff\xd8\xffnot-a-real-jpeg").decode("ascii")
        res = c.post(
            "/api/road-damage/phone-reports",
            json=_payload(photo_base64=fake_jpeg),
            headers={"X-Report-Token": REPORT_TOKEN},
        )
        assert res.status_code == 422
        assert not s.evidence_dir.exists() or list(s.evidence_dir.iterdir()) == []


def test_phone_report_rejects_poor_gps_and_stale_fix(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    with TestClient(create_app(s)) as c:
        headers = {"X-Report-Token": REPORT_TOKEN}
        bad_acc = c.post("/api/road-damage/phone-reports", json=_payload(accuracy_m=120.0), headers=headers)
        assert bad_acc.status_code == 422

        # Reset client rate-limit bucket to test stale fix immediately
        c.app.state.phone_report_times.clear()
        stale = c.post("/api/road-damage/phone-reports", json=_payload(fix_age_s=25.0), headers=headers)
        assert stale.status_code == 422
        assert not s.evidence_dir.exists() or list(s.evidence_dir.iterdir()) == []


def test_phone_report_rate_limit_blocks_immediate_repeat(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as c:
        headers = {"X-Report-Token": REPORT_TOKEN}
        assert c.post("/api/road-damage/phone-reports", json=_payload(), headers=headers).status_code == 201
        assert c.post("/api/road-damage/phone-reports", json=_payload(), headers=headers).status_code == 429


def test_two_independent_rides_create_hotspot_and_get_is_read_only(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    app = create_app(s)
    with TestClient(app) as c:
        headers = {"X-Report-Token": REPORT_TOKEN}
        r1 = c.post("/api/rides/start").json()
        res1 = c.post("/api/road-damage/phone-reports", json=_payload(ride_session_id=r1["id"]), headers=headers)
        assert res1.status_code == 201
        c.post(f"/api/rides/{r1['id']}/end")

        c.app.state.phone_report_times.clear()
        r2 = c.post("/api/rides/start").json()
        res2 = c.post("/api/road-damage/phone-reports", json=_payload(ride_session_id=r2["id"]), headers=headers)
        assert res2.status_code == 201
        assert res2.json()["incident_id"] == res1.json()["incident_id"]

        # GET hotspots returns the hotspot without modifying rows.
        with app.state.session_factory() as db:
            before_ids = [h.id for h in db.query(RoadHotspot).all()]
        hs = c.get("/api/road-damage/hotspots").json()
        assert hs["count"] == 1
        assert hs["hotspots"][0]["independent_report_count"] == 2
        with app.state.session_factory() as db:
            after_ids = [h.id for h in db.query(RoadHotspot).all()]
        assert before_ids == after_ids

        # List incidents reflects batched independent report count.
        listed = c.get("/api/road-damage/incidents").json()
        assert listed["count"] == 1
        assert listed["incidents"][0]["independent_report_count"] == 2


def test_evidence_upload_sends_apikey_and_bearer(tmp_path: Path) -> None:
    s = _settings(
        tmp_path,
        supabase_url="https://example.supabase.co",
        supabase_secret_key="test-secret-key",
        supabase_bucket="evidence",
    )
    store = EvidenceStore(s)
    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    store._client = MagicMock()
    store._client.post.return_value = mock_response
    try:
        assert store.upload("a" * 24 + ".jpg", b"\xff\xd8\xff") is True
        _, kwargs = store._client.post.call_args
        assert kwargs["headers"]["apikey"] == "test-secret-key"
        assert kwargs["headers"]["Authorization"] == "Bearer test-secret-key"
    finally:
        store.close()
