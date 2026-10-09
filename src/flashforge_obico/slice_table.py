"""Reading the printer's progress by the slice of the file it prints.

A Flashforge's `printProgress` is how far it has read through the G-code file, by bytes, and its
`printLayer` can run ahead of the layer printing. On 2026-10-09 a Creator 5 Pro said layer 38 of 57 at
20.6 % while layer 36 printed, and a remaining time projected from the bytes read 16 h where about 5 h
were left: the board's colour-heavy top layers held 80 % of the file and little of the time.

OrcaMCP knows the slice. When it starts a print it posts the file's table here (POST /api/slice-table):
where each layer starts in the file and the slicer's time before it. The table turns the printer's byte
progress into the layer printing, the share of the work done and the time left at the pace so far. The
JSON is OrcaMCP's `FlashforgeJobProgress::to_json`, and `read` is its `FlashforgeJobProgress::read`.
"""
from __future__ import annotations

import bisect
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass

from .flashforge.snapshot import MIN_PROGRESS_FOR_ESTIMATE, PrinterSnapshot

MAX_LAYERS = 200_000
MAX_BODY_BYTES = 8 * 1024 * 1024
KEEP_TABLES = 16


@dataclass(frozen=True)
class SliceTable:
    file_bytes: int
    layer_start_bytes: tuple[int, ...]   # ascending; layer i + 1 starts here
    layer_start_s: tuple[float, ...]     # the slicer's seconds before it
    total_s: float


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_table(obj) -> SliceTable:
    """The table OrcaMCP sends, checked as OrcaMCP's SliceTable::valid checks it. ValueError otherwise."""
    if not isinstance(obj, dict):
        raise ValueError("table must be an object")
    file_bytes, total_s, layers = obj.get("bytes"), obj.get("total_s"), obj.get("layers")
    if not _is_int(file_bytes) or file_bytes <= 0:
        raise ValueError("bytes must be a positive integer")
    if not _is_number(total_s) or not total_s > 0:
        raise ValueError("total_s must be a positive number")
    if not isinstance(layers, list) or not layers or len(layers) > MAX_LAYERS:
        raise ValueError(f"layers must be a list of 1 to {MAX_LAYERS} [byte, seconds] pairs")
    starts, seconds = [], []
    for layer in layers:
        if not (isinstance(layer, list) and len(layer) == 2 and _is_int(layer[0]) and _is_number(layer[1])):
            raise ValueError("each layer must be [byte, seconds]")
        byte, second = layer
        if not 0 <= byte < file_bytes or not 0 <= second <= total_s:
            raise ValueError("a layer starts outside the file or the slicer's time")
        if starts and (byte <= starts[-1] or second < seconds[-1]):
            raise ValueError("layers must be in file order")
        starts.append(byte)
        seconds.append(float(second))
    return SliceTable(file_bytes, tuple(starts), tuple(seconds), float(total_s))


def parse_post(body: bytes) -> tuple[str, SliceTable]:
    """The body of POST /api/slice-table: {"file_name": ..., "table": {...}}. ValueError when it is not one."""
    if len(body) > MAX_BODY_BYTES:
        raise ValueError("body too large")
    try:
        obj = json.loads(body or b"{}")
    except ValueError:
        raise ValueError("body must be JSON") from None
    name = obj.get("file_name") if isinstance(obj, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise ValueError("file_name must be the name the printer reports")
    return name, parse_table(obj.get("table"))


@dataclass(frozen=True)
class Reading:
    layer: int        # 1-based; the start G-code counts as the first layer's
    layers: int
    work_done: float  # the share of the slicer's time done, 0..1


def read(table: SliceTable, progress: float) -> Reading:
    """What a byte progress (0..1) means on the sliced file. Within a layer, time is spread over its bytes."""
    starts, seconds = table.layer_start_bytes, table.layer_start_s
    n = len(starts)
    at = min(max(progress, 0.0), 1.0) * table.file_bytes
    i = bisect.bisect_right(starts, at) - 1
    if i < 0:  # the start G-code: the first layer's, its time spread from 0
        return Reading(1, n, seconds[0] * at / starts[0] / table.total_s)
    to_b = starts[i + 1] if i + 1 < n else table.file_bytes
    to_s = seconds[i + 1] if i + 1 < n else table.total_s
    within = min(max((at - starts[i]) / (to_b - starts[i]), 0.0), 1.0) if to_b > starts[i] else 0.0
    done_s = seconds[i] + within * (to_s - seconds[i])
    return Reading(i + 1, n, min(max(done_s / table.total_s, 0.0), 1.0))


class SliceTables:
    """The tables OrcaMCP posted, by file name, the latest few. Read by the poll loop, written by the console."""

    def __init__(self, keep: int = KEEP_TABLES):
        self._keep = keep
        self._tables: OrderedDict[str, SliceTable] = OrderedDict()
        self._lock = threading.Lock()

    def put(self, file_name: str, table: SliceTable) -> None:
        with self._lock:
            self._tables.pop(file_name, None)
            self._tables[file_name] = table
            while len(self._tables) > self._keep:
                self._tables.popitem(last=False)

    def get(self, file_name: str) -> SliceTable | None:
        with self._lock:
            return self._tables.get(file_name)


@dataclass(frozen=True)
class JobProgress:
    """The job's layer, layer count, work done and time left: from the slice when OrcaMCP posted the
    printing file's table (source "slice"), else the printer's own numbers (source "printer")."""
    layer: int | None
    total_layers: int | None
    work_done: float
    remaining_est_s: int | None
    source: str


def project_remaining_s(duration_s: int, done: float) -> int | None:
    if duration_s <= 0 or done < MIN_PROGRESS_FOR_ESTIMATE:
        return None
    return int(round(duration_s * (1.0 - done) / done))


def job_progress(snapshot: PrinterSnapshot, table: SliceTable | None) -> JobProgress:
    if table is None or not snapshot.has_job:
        return JobProgress(snapshot.layer, snapshot.total_layers, snapshot.progress,
                           snapshot.remaining_estimate_s, "printer")
    reading = read(table, snapshot.progress)
    return JobProgress(reading.layer, reading.layers, reading.work_done,
                       project_remaining_s(snapshot.duration_s, reading.work_done), "slice")
