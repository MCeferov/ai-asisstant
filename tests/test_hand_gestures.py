"""GestureEngine tests with synthetic hands — no camera, no mouse.

The hand is built in normalised image space (aspect 1.0 for simplicity),
fingers pointing up, palm size `S`. Poses mirror what MediaPipe reports for a
real hand closely enough for the ratios the engine uses.
"""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.hand_control import GestureConfig, GestureEngine, OneEuroFilter  # noqa: E402

S = 0.15  # palm size (wrist → middle knuckle)
SCREEN = (1920, 1080)
DT = 1 / 30


def hand(cx: float, cy: float, pose: str = "open") -> list[tuple[float, float]]:
    """21 landmarks; (cx, cy) is the middle knuckle."""
    pts = [(0.0, 0.0)] * 21
    pts[0] = (cx, cy + S)                                   # wrist
    mcps = {5: cx - 0.25 * S, 9: cx, 13: cx + 0.22 * S, 17: cx + 0.42 * S}
    fingers = {5: (6, 7, 8), 9: (10, 11, 12), 13: (14, 15, 16), 17: (18, 19, 20)}
    extended = {
        "open": {5, 9, 13, 17}, "pinch_left": {9, 13, 17}, "pinch_right": {5, 13, 17},
        "fist": set(), "two_up": {5, 9},
    }[pose]
    for mcp, x in mcps.items():
        pip, dip, tip = fingers[mcp]
        pts[mcp] = (x, cy)
        if mcp in extended:
            pts[pip], pts[dip], pts[tip] = (x, cy - 0.45 * S), (x, cy - 0.7 * S), (x, cy - 0.9 * S)
        else:
            pts[pip], pts[dip], pts[tip] = (x, cy - 0.3 * S), (x, cy - 0.05 * S), (x, cy + 0.25 * S)
    # Thumb chain.
    pts[1], pts[2], pts[3] = (cx - 0.35 * S, cy + 0.8 * S), (cx - 0.5 * S, cy + 0.6 * S), (cx - 0.6 * S, cy + 0.45 * S)
    pts[4] = (cx - 0.65 * S, cy + 0.3 * S)
    if pose == "pinch_left":
        pts[8] = (cx - 0.3 * S, cy - 0.55 * S)              # index half-bent toward thumb
        pts[4] = (pts[8][0] - 0.03 * S, pts[8][1] + 0.03 * S)
    elif pose == "pinch_right":
        pts[12] = (cx - 0.1 * S, cy - 0.55 * S)
        pts[4] = (pts[12][0] - 0.03 * S, pts[12][1] + 0.03 * S)
    elif pose == "fist":
        pts[4] = (cx - 0.2 * S, cy + 0.15 * S)              # thumb tucked over the fingers
    return pts


def engine(**overrides) -> GestureEngine:
    return GestureEngine(GestureConfig(*SCREEN, **overrides))


def run(eng, frames, t0=1.0):
    """frames: list of (cx, cy, pose) or None (hand lost). Returns outputs."""
    outs, t = [], t0
    for f in frames:
        outs.append(eng.lost(t) if f is None else eng.update(hand(*f), t, aspect=1.0))
        t += DT
    return outs


def events(outs):
    return [e for o in outs for e in o.events]


def test_centre_of_frame_maps_to_centre_of_screen():
    out = run(engine(), [(0.5, 0.5 + 0.0, "open")] * 5)[-1]
    # Anchor is between the index and middle knuckles, slightly left of cx.
    x, y = out.cursor
    assert abs(x - SCREEN[0] / 2) < 60 and abs(y - SCREEN[1] / 2) < 5, out.cursor
    assert out.mode == "move"


def test_active_box_reaches_screen_corners():
    eng = engine(frame_margin=0.18)
    out = run(eng, [(0.12, 0.12, "open")] * 20)[-1]
    assert out.cursor[0] <= 1 and out.cursor[1] <= 1, out.cursor
    out = run(eng, [(0.9, 0.9, "open")] * 40, t0=3.0)[-1]
    assert out.cursor[0] >= SCREEN[0] - 3 and out.cursor[1] >= SCREEN[1] - 3, out.cursor


def test_quick_pinch_is_one_left_click_and_cursor_holds_still():
    eng = engine()
    run(eng, [(0.5, 0.5, "open")] * 10)
    before = eng.update(hand(0.5, 0.5), 2.0, aspect=1.0).cursor
    outs = run(eng, [(0.5, 0.5, "pinch_left")] * 4 + [(0.52, 0.5, "open")] * 3, t0=2.1)
    assert events(outs) == [("click", "left")], events(outs)
    pinch_cursors = {o.cursor for o in outs if o.mode == "pinch"}
    assert pinch_cursors == {before}, (pinch_cursors, before)


def test_single_noisy_pinch_frame_does_not_click():
    eng = engine()
    outs = run(eng, [(0.5, 0.5, "open")] * 5 + [(0.5, 0.5, "pinch_left")]
               + [(0.5, 0.5, "open")] * 5)
    assert events(outs) == [], events(outs)


def test_held_pinch_drags_instead_of_clicking():
    eng = engine(drag_hold_sec=0.35)
    hold = [(0.5 + i * 0.005, 0.5, "pinch_left") for i in range(20)]   # ~0.66 s, moving
    outs = run(eng, [(0.5, 0.5, "open")] * 5 + hold + [(0.6, 0.5, "open")] * 3)
    assert events(outs) == [("down", "left"), ("up", "left")], events(outs)
    drag_x = [o.cursor[0] for o in outs if o.mode == "drag"]
    assert drag_x and drag_x[-1] > drag_x[0], "cursor must follow the hand while dragging"


def test_thumb_middle_pinch_is_right_click():
    eng = engine()
    outs = run(eng, [(0.5, 0.5, "open")] * 5 + [(0.5, 0.5, "pinch_right")] * 4
               + [(0.5, 0.5, "open")] * 3)
    assert events(outs) == [("click", "right")], events(outs)


def test_fist_pauses_cursor_and_never_clicks():
    eng = engine()
    start = run(eng, [(0.5, 0.5, "open")] * 10)[-1].cursor
    outs = run(eng, [(0.3 + i * 0.02, 0.4, "fist") for i in range(15)], t0=2.0)
    assert all(o.mode == "pause" for o in outs)
    assert {o.cursor for o in outs} == {start}
    assert events(outs) == []


def test_two_finger_pose_scrolls_in_the_direction_of_motion():
    eng = engine()
    up = run(eng, [(0.5, 0.5 - i * 0.01, "two_up") for i in range(30)])
    notches = [e[1] for e in events(up)]
    assert notches and all(n > 0 for n in notches), notches
    down = run(eng, [(0.5, 0.5, "open")] + [(0.5, 0.5 + i * 0.01, "two_up") for i in range(30)], t0=5.0)
    notches = [e[1] for e in events(down)]
    assert notches and all(n < 0 for n in notches), notches


def test_losing_the_hand_mid_drag_releases_the_button():
    eng = engine(lost_release_sec=0.5)
    run(eng, [(0.5, 0.5, "open")] * 3 + [(0.5, 0.5, "pinch_left")] * 15)
    assert eng.dragging
    t_end = 1.0 + 18 * DT
    outs = run(eng, [None] * 6, t0=t_end)                   # 0.2 s: still held
    assert events(outs) == [] and eng.dragging
    outs = run(eng, [None] * 15, t0=t_end + 6 * DT)
    assert events(outs) == [("up", "left")], events(outs)
    assert not eng.dragging


def test_losing_the_hand_mid_pinch_does_not_click():
    eng = engine()
    outs = run(eng, [(0.5, 0.5, "open")] * 3 + [(0.5, 0.5, "pinch_left")] * 3
               + [None] * 3 + [(0.5, 0.5, "open")] * 3)
    assert events(outs) == [], events(outs)


def test_one_euro_filter_reduces_jitter_when_still():
    rng = random.Random(7)
    filt = OneEuroFilter(min_cutoff=1.0, beta=0.007)
    raw, smooth = [], []
    for i in range(120):
        x = 960 + rng.uniform(-8, 8)
        raw.append(x)
        smooth.append(filt(x, i * DT))
    spread = lambda v: max(v[40:]) - min(v[40:])  # noqa: E731
    assert spread(smooth) < spread(raw) * 0.5, (spread(smooth), spread(raw))


def test_one_euro_filter_keeps_up_with_fast_motion():
    filt = OneEuroFilter(min_cutoff=1.0, beta=0.007)
    out = 0.0
    for i in range(15):                                     # 0.5 s sweep across the screen
        out = filt(i * 128.0, i * DT)
    assert out > 1792 * 0.85, out


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  FAIL  {name}: {exc}")
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)
