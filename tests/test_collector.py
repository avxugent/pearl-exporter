"""pearl_exporter.run_probe: stub device -> Prometheus registry."""

from __future__ import annotations

import pearl_exporter


def _value(registry, name, labels=None):
    return registry.get_sample_value(name, labels or {})


def test_full_probe_exports_every_metric(stub_device):
    reg = pearl_exporter.run_probe(stub_device.url, "u", "p")

    assert _value(reg, "probe_success") == 1
    assert _value(reg, "probe_duration_seconds") > 0
    assert (
        _value(
            reg,
            "pearl_system_info",
            {
                "version": "4.24.3",
                "revision": "abc123",
                "product_id": "87",
                "product_name": "Pearl Mini",
                "uptime": "3600",
            },
        )
        == 1
    )
    assert _value(reg, "pearl_cpu_info", {"type": "load"}) == 42
    assert _value(reg, "pearl_cpu_info", {"type": "load_high"}) == 1
    assert _value(reg, "pearl_cpu_temp") == 55.5
    assert _value(reg, "pearl_storage", {"type": "total"}) == 1000
    assert _value(reg, "pearl_storage", {"type": "free"}) == 400
    assert _value(reg, "pearl_recorder_info", {"id": "1"}) == 1
    assert _value(reg, "pearl_recorder_info", {"id": "m1"}) == 0
    ch = {"id": "1", "status": "started"}
    assert _value(reg, "pearl_channels_info", {**ch, "type": "nosignal"}) == 0
    assert _value(reg, "pearl_channels_info", {**ch, "type": "bitrate"}) == 8000
    assert _value(reg, "pearl_channels_info", {**ch, "type": "duration"}) == 120
    assert _value(reg, "pearl_sdi_status", {"resolution": "1280x720"}) == 25
    assert _value(reg, "pearl_hdmi_status", {"resolution": "1920x1080"}) == 30
    assert _value(reg, "pearl_rca_audio_status", {"channel": "left", "type": "peak"}) == -12
    assert _value(reg, "pearl_rca_audio_status", {"channel": "right", "type": "rms"}) == -21
    assert _value(reg, "pearl_xlr_audio_status", {"channel": "left", "type": "rms"}) == -16
    assert _value(reg, "pearl_xlr_audio_status", {"channel": "right", "type": "peak"}) == -7
    assert _value(reg, "pearl_scheduled_events") == 3
    assert _value(reg, "pearl_finished_events") == 2
    assert _value(reg, "pearl_last_recording") == 1700003600


def test_every_endpoint_is_called_once(stub_device):
    pearl_exporter.run_probe(stub_device.url, "u", "p")
    paths = sorted(p for p, _ in stub_device.requests)
    assert paths == sorted(stub_device.responses)


def test_one_failing_endpoint_keeps_the_others(stub_device):
    stub_device.statuses["/api/v2.0/system/storages/main/status"] = 500
    reg = pearl_exporter.run_probe(stub_device.url, "u", "p")

    assert _value(reg, "probe_success") == 0
    assert _value(reg, "pearl_storage", {"type": "total"}) is None
    assert _value(reg, "pearl_cpu_temp") == 55.5
    assert _value(reg, "pearl_scheduled_events") == 3


def test_system_info_needs_firmware_and_status(stub_device):
    stub_device.statuses["/api/v2.0/system/firmware"] = 401
    reg = pearl_exporter.run_probe(stub_device.url, "u", "p")
    families = {m.name for m in reg.collect() if m.samples}
    assert "pearl_system_info" not in families
    assert _value(reg, "pearl_cpu_temp") == 55.5


def test_missing_sources_and_short_audio_arrays(stub_device):
    stub_device.responses["/api/sources/status?ids=D2P0.hdmi-a,D2P0.sdi"] = {"result": []}
    stub_device.responses["/api/sources/D2P0.analog-a/audiolevels"] = {
        "result": {"peak": [-1.0], "rms": []}
    }
    reg = pearl_exporter.run_probe(stub_device.url, "u", "p")
    families = {m.name for m in reg.collect() if m.samples}
    assert "pearl_sdi_status" not in families
    assert "pearl_hdmi_status" not in families
    assert "pearl_rca_audio_status" not in families
    assert _value(reg, "probe_success") == 1


def test_unreachable_device_reports_failure():
    reg = pearl_exporter.run_probe("http://127.0.0.1:1", "u", "p")
    assert _value(reg, "probe_success") == 0
    assert _value(reg, "probe_duration_seconds") is not None
    # Labelled families stay empty. Unlabelled gauges still emit their default 0.
    families = {m.name for m in reg.collect() if m.samples}
    assert "pearl_system_info" not in families
    assert "pearl_storage" not in families


def test_malformed_payload_sets_probe_success_zero(stub_device):
    # A non-numeric value makes float() raise inside the metric-building block.
    stub_device.responses["/api/v2.0/system/status"]["result"]["cpuload"] = "n/a"
    reg = pearl_exporter.run_probe(stub_device.url, "u", "p")
    assert _value(reg, "probe_success") == 0
    assert _value(reg, "probe_duration_seconds") is not None
