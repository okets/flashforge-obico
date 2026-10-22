"""Reading the printer's byte progress by the slice OrcaMCP posts.

The JSON below is what OrcaMCP's FlashforgeJobProgress::to_json writes for its own test table
(test_flashforge_job_progress.cpp, `three_layers`), so the two sides read the same file the same way:
three layers in a 1000-byte file, layer 1 from byte 100 after 10 s of start G-code, layer 2 from byte
200 after 70 s, layer 3 from byte 600 after 80 s, 100 s in all. Layer 2 is most of the time and little
of the file, layer 3 the reverse.
"""
import json

import pytest

from flashforge_obico.__main__ import _mount_console
from flashforge_obico.console.status import build_console_status
from flashforge_obico.flashforge.snapshot import parse_snapshot
from flashforge_obico.job_tracker import JobTracker
from flashforge_obico.obico.status import PRINTING, build_status
from flashforge_obico.slice_table import (SliceTables, job_progress, parse_post, parse_table, read)

ORCAMCP_JSON = '{"bytes":1000,"layers":[[100,10.0],[200,70.0],[600,80.0]],"total_s":100.0}'
# The same table with one time point inside layer 2, as OrcaMCP writes it: its first 40 bytes take 9 of its 10 s.
ORCAMCP_MARKED_JSON = '{"bytes":1000,"layers":[[100,10.0],[200,70.0],[600,80.0]],"marks":[[240,79.0]],"total_s":100.0}'


def table():
    return parse_table(json.loads(ORCAMCP_JSON))


def printing(detail, progress, duration_s, name="job.gcode.3mf"):
    detail.update(status="printing", printFileName=name, printProgress=progress, printDuration=duration_s,
                  printLayer=2, targetPrintLayer=3)
    return parse_snapshot(detail)


def test_the_layer_printing_is_the_last_one_started_at_the_byte_progress():
    t = table()
    assert [read(t, p).layer for p in (0.0, 0.15, 0.2, 0.59, 0.6, 1.0)] == [1, 1, 2, 2, 3, 3]
    assert read(t, 0.5).layers == 3


def test_the_work_done_is_the_slicers_time_spread_evenly_within_a_layer():
    t = table()
    assert read(t, 0.0).work_done == pytest.approx(0.0)
    assert read(t, 0.05).work_done == pytest.approx(0.05)   # halfway through the start G-code's 10 s
    assert read(t, 0.2).work_done == pytest.approx(0.7)
    assert read(t, 0.24).work_done == pytest.approx(0.71)   # a tenth of layer 2's bytes, a tenth of its 10 s
    assert read(t, 0.8).work_done == pytest.approx(0.9)
    assert read(t, 1.0).work_done == pytest.approx(1.0)


def test_a_job_with_its_slice_is_read_by_it(detail):
    snap = printing(detail, 0.8, 9000)
    assert snap.remaining_estimate_s == 2250                 # from bytes: 9000 * 0.2 / 0.8
    job = job_progress(snap, table())
    assert (job.source, job.layer, job.total_layers) == ("slice", 3, 3)
    assert job.work_done == pytest.approx(0.9)
    assert job.remaining_est_s == 1000                       # from time: 9000 * 0.1 / 0.9


def test_a_job_without_a_slice_keeps_the_printers_numbers(detail):
    job = job_progress(printing(detail, 0.8, 9000), None)
    assert (job.source, job.layer, job.total_layers, job.work_done, job.remaining_est_s) == ("printer", 2, 3, 0.8, 2250)


def test_too_little_done_projects_nothing(detail):
    t = parse_table({"bytes": 1000, "layers": [[100, 0.0], [200, 70.0], [600, 80.0]], "total_s": 100.0})
    job = job_progress(printing(detail, 0.101, 60), t)
    assert job.source == "slice" and job.layer == 1 and job.remaining_est_s is None


@pytest.mark.parametrize("bad", [
    None, [], {"bytes": 0, "total_s": 100, "layers": [[1, 1]]},
    {"bytes": 1000, "total_s": 100, "layers": []},
    {"bytes": 1000, "total_s": 100, "layers": [[600, 80], [200, 70]]},   # not in file order
    {"bytes": 100, "total_s": 100, "layers": [[200, 70]]},               # past the end of the file
    {"bytes": 1000, "total_s": 100, "layers": [["a", 70]]},
    {"bytes": 1000, "total_s": 100, "layers": [[True, 70]]},
    {"bytes": 1000, "total_s": 100, "layers": [[100, 10]], "marks": [[50, 5]]},              # before layer 1
    {"bytes": 1000, "total_s": 100, "layers": [[100, 10], [200, 70]], "marks": [[200, 70]]},  # on a layer start
    {"bytes": 1000, "total_s": 100, "layers": [[100, 10], [200, 70]], "marks": [[150, 80]]},  # back in time
    {"bytes": 1000, "total_s": 100, "layers": [[100, 10]], "marks": {}},
])
def test_a_table_that_is_not_one_is_refused(bad):
    with pytest.raises(ValueError):
        parse_table(bad)


def test_the_work_done_inside_a_layer_follows_its_time_points():
    marked = parse_table(json.loads(ORCAMCP_MARKED_JSON))
    assert read(marked, 0.22).work_done == pytest.approx(0.745)  # halfway to the mark
    assert read(marked, 0.42).work_done == pytest.approx(0.795)  # halfway from it to layer 3
    assert read(marked, 0.42).layer == 2 and read(marked, 0.42).layers == 3  # a time point is no layer


def test_a_post_names_the_file_the_printer_reports():
    name, t = parse_post(json.dumps({"file_name": "job.gcode.3mf", "table": json.loads(ORCAMCP_JSON)}).encode())
    assert name == "job.gcode.3mf" and t.layer_start_bytes == (100, 200, 600)
    for body in (b"", b"[]", b"not json", json.dumps({"table": json.loads(ORCAMCP_JSON)}).encode()):
        with pytest.raises(ValueError):
            parse_post(body)


def test_the_store_keeps_the_latest_tables_by_file_name():
    tables = SliceTables(keep=2)
    tables.put("a", table())
    tables.put("b", table())
    tables.put("a", table())   # a again: now the newest
    tables.put("c", table())   # b, the oldest, goes
    assert tables.get("a") is not None and tables.get("c") is not None and tables.get("b") is None


def test_the_console_and_obico_show_the_job_read_by_its_slice(detail):
    snap = printing(detail, 0.8, 9000)
    job = job_progress(snap, table())
    console = build_console_status(snapshot=snap, progress=job, state_text="Printing", obico_connected=True,
                                   pending_command=None, viewing=False, cameras=[], version="x", now=1.0)["printer"]
    assert console["progress"] == 0.8 and console["work_done"] == pytest.approx(0.9)
    assert (console["progress_source"], console["layer"], console["total_layers"], console["remaining_est_s"]) == \
        ("slice", 3, 3, 1000)

    tracker = JobTracker()
    tracker.observe(snap, 1.0)
    status = build_status(snap, tracker, PRINTING, 2.0, progress=job)
    assert status["progress"]["completion"] == pytest.approx(90.0)
    assert status["progress"]["printTimeLeft"] == 1000
    assert status["currentLayerHeight"] == 3 and status["file_metadata"]["obico"]["totalLayerCount"] == 3


class FakeServer:
    def __init__(self):
        self.routes = {}

    def add_route(self, method, pattern, handler):
        self.routes[(method, pattern)] = handler


class FakeAgent:
    def __init__(self):
        self.slice_tables = SliceTables()


def test_the_console_takes_a_posted_slice_table():
    server, agent = FakeServer(), FakeAgent()
    _mount_console(server, agent)
    post = server.routes[("POST", r"^/api/slice-table$")]

    code, _, body = post(None, json.dumps({"file_name": "job.gcode.3mf", "table": json.loads(ORCAMCP_JSON)}).encode())
    assert code == 200 and json.loads(body) == {"file_name": "job.gcode.3mf", "layers": 3}
    assert agent.slice_tables.get("job.gcode.3mf") is not None

    code, _, body = post(None, b'{"file_name": "x"}')
    assert code == 400 and "table" in json.loads(body)["error"]
