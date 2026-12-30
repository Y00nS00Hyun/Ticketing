"""모의 사이트의 공통 화면."""

from __future__ import annotations

import html
import json
import random

from mock_server.scenario import Layout

STYLE = """
:root { --ink:#1c1b22; --muted:#6b6875; --line:#e3e1e8; --accent:#5b4bd6; --bg:#f7f6fa; }
* { box-sizing:border-box; }
body { margin:0; font:15px/1.6 "Malgun Gothic","Apple SD Gothic Neo",sans-serif;
  color:var(--ink); background:var(--bg); }
header { padding:12px 24px; background:#fff; border-bottom:1px solid var(--line);
  color:var(--muted); font-size:13px; }
main { max-width:960px; margin:24px auto; padding:24px; background:#fff;
  border:1px solid var(--line); border-radius:12px; }
h1 { font-size:22px; margin:0 0 8px; } h2 { font-size:16px; margin:24px 0 8px; }
p { margin:6px 0; } .muted { color:var(--muted); } .error { color:#c0262d; font-weight:600; }
.big { font-size:40px; font-weight:700; font-variant-numeric:tabular-nums; margin:12px 0; }
button, .button { font:inherit; padding:10px 18px; border-radius:8px; border:1px solid var(--accent);
  background:var(--accent); color:#fff; cursor:pointer; text-decoration:none; display:inline-block; }
button:disabled { background:#cfccd8; border-color:#cfccd8; cursor:not-allowed; }
button.plain, .button.plain { background:#fff; color:var(--accent); }
input, select { font:inherit; padding:9px 12px; border:1px solid var(--line); border-radius:8px; }
label { display:block; margin:12px 0; } form { margin:0; }
table { border-collapse:collapse; width:100%; } td, th { padding:8px; text-align:left;
  border-bottom:1px solid var(--line); }
.row { display:flex; gap:12px; align-items:center; flex-wrap:wrap; }
.map { position:relative; margin:16px auto; background:#fff; }
.seat { position:absolute; padding:0; border:0; border-radius:4px; }
.stage { position:absolute; background:#33313c; color:#fff; border-radius:6px; font-size:13px;
  display:flex; align-items:center; justify-content:center; letter-spacing:.3em; }
.slots { display:grid; grid-template-columns:repeat(auto-fill,minmax(180px,1fr)); gap:10px; }
.slots button { background:#fff; color:var(--ink); border-color:var(--line); text-align:left; }
.slots button:disabled { background:#f1f0f4; color:#a3a0ad; }
"""


class Marks:
    """화면 요소에 붙이는 표시. 화면 개편 시나리오에서는 표시 방식이 달라진다."""

    def __init__(self, layout: Layout) -> None:
        self._layout = layout

    def __call__(self, name: str) -> str:
        if self._layout == "v1":
            return f'data-testid="{name}"'
        if self._layout == "v2":
            return f'aria-label="{name}"'
        return ""


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def script(code: str, **values: object) -> str:
    """파이썬 값을 JSON으로 넘긴 뒤 실행하는 스크립트."""
    data = json.dumps(values, ensure_ascii=False).replace("</", "<\\/")
    return f"<script>(() => {{ const data = {data};\n{code}\n}})();</script>"


def page(title: str, body: str, *, mark: str = "", scripts: str = "") -> str:
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        f"<title>{esc(title)}</title><style>{STYLE}</style></head><body>"
        "<header>연습용 모의 사이트입니다. 실제 예약과 결제는 일어나지 않습니다.</header>"
        f"<main {mark}>{body}</main>{scripts}</body></html>"
    )


POLL_OPEN = """
const button = document.getElementById(data.button);
const left = document.getElementById(data.left);
const poll = async () => {
  try {
    const state = await (await fetch('/api/open')).json();
    if (state.open) {
      left.textContent = '예약이 열렸습니다';
      if (data.reload) { location.reload(); return; }
      button.disabled = false;
      return;
    }
    left.textContent = `오픈까지 ${Math.ceil(state.seconds)}초`;
  } catch (error) { /* 다음 확인 때 다시 시도한다 */ }
  setTimeout(poll, 250);
};
poll();
"""

POLL_QUEUE = """
const position = document.getElementById('position');
const poll = async () => {
  try {
    const state = await (await fetch('/api/queue')).json();
    position.textContent = state.position.toLocaleString('ko-KR');
    if (state.position === 0) { location.replace(data.next); return; }
  } catch (error) { /* 다음 확인 때 다시 시도한다 */ }
  setTimeout(poll, 250);
};
poll();
"""

HOLD_TIMER = """
const left = document.getElementById('hold-left');
const end = performance.now() + data.seconds * 1000;
const tick = () => {
  const seconds = Math.ceil((end - performance.now()) / 1000);
  if (seconds <= 0) { location.replace('/expired'); return; }
  left.textContent = `${Math.floor(seconds / 60)}분 ${seconds % 60}초`;
  setTimeout(tick, 250);
};
tick();
"""


def challenge_image(answer: str) -> str:
    """사람이 읽는 연습용 보안문자 그림."""
    rng = random.Random(answer)
    letters = "".join(
        f'<text x="{28 + i * 34}" y="{46 + rng.randint(-6, 6)}" '
        f'transform="rotate({rng.randint(-18, 18)} {28 + i * 34} 42)" '
        f'font-size="34" font-family="Georgia" fill="#3b3560">{letter}</text>'
        for i, letter in enumerate(answer)
    )
    lines = "".join(
        f'<path d="M0 {rng.randint(10, 60)} Q100 {rng.randint(0, 70)} 200 {rng.randint(10, 60)}" '
        'stroke="#b9b3dd" fill="none" stroke-width="2"/>'
        for _ in range(3)
    )
    return (
        '<svg width="200" height="70" role="img" aria-label="보안문자 그림" '
        f'style="background:#f1eff9;border-radius:8px">{lines}{letters}</svg>'
    )
