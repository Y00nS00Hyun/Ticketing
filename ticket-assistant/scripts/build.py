"""실행 파일을 만들고, 만든 파일이 스스로 점검하게 한다: python scripts/build.py"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from importlib.metadata import Distribution, distribution, packages_distributions
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from PyInstaller.archive.readers import pkg_archive_contents
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication

from ticket_assistant.gui.theme import INK, pixmap

NAME = "Ticket Assistant"
ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "src" / "ticket_assistant"
WORK = ROOT / "build"
BUNDLE = ROOT / "dist" / NAME
PROGRAM = BUNDLE / f"{NAME}.exe"

# 자동으로 예매하는 시험용 코드는 배포하지 않는다.
FORBIDDEN = ("mock_server.autopilot", "tests")
# 앱이 쓰지 않는데 딸려 오는 것: 패키지 설치 도구, OpenCV의 동영상 읽기, Qt의 소프트웨어 3D,
# Playwright의 녹화기와 기록 보기 화면(안에 든 React 등의 고지도 빠져 있다)
UNUSED_MODULES = ("setuptools",)
UNUSED_FILES = (
    "opencv_videoio_ffmpeg*.dll",
    "opengl32sw.dll",
    "playwright/driver/package/lib/vite",
)
LICENSE_NAMES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "ThirdParty")
# 패키지에 빠진 전문은 여기에 패키지 이름으로 폴더를 만들어 둔다. Qt의 것은 두 패키지가 함께 쓴다.
EXTRA_LICENSES = ROOT / "docs" / "licenses"
SHARED_LICENSES = {"qt": ("pyside6-essentials", "shiboken6")}
NOTICE = "NOTICE.txt"
CHECK_TIMEOUT = 300


def make_icon(path: Path) -> None:
    """창 아이콘과 같은 그림으로 .ico 파일을 만든다."""
    app = QGuiApplication([NAME, "-platform", "offscreen"])
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        pixmap("app", INK, size, 1.0).save(buffer, "PNG")
        images.append((size, buffer.data().data()))
    pixmap.cache_clear()
    del app
    # ICO 형식: 머리말 6바이트, 그림마다 정보 16바이트, 이어서 PNG 자료
    offset = 6 + 16 * len(images)
    header = struct.pack("<HHH", 0, 1, len(images))
    for size, data in images:
        side = size % 256  # 256은 0으로 적는다
        header += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(header + b"".join(data for _, data in images))


def remove(path: Path) -> None:
    """백신이나 탐색기가 파일을 잠깐 잡고 있으면 바로 지워지지 않는다. 몇 번 다시 해 본다."""
    for _ in range(10):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            with contextlib.suppress(PermissionError):
                path.unlink(missing_ok=True)
        if not path.exists():
            return
        time.sleep(1)
    raise SystemExit(f"{path}를 지우지 못했습니다. 앱이 켜져 있으면 끝내고 다시 해 주세요.")


def clean_environment() -> dict[str, str]:
    """PATH에 Windows 폴더만 남긴 환경.

    그대로 두면 이 PC에 깔린 다른 프로그램(Git, Java 등)의 DLL이 실행 파일에 섞인다.
    점검할 때는 그 DLL이 빠진 파일을 대신 채워, 다른 PC에서만 실패하게 된다.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "VIRTUAL_ENV"))}
    windows = Path(env["SYSTEMROOT"])
    return env | {"PATH": f"{windows / 'System32'}{os.pathsep}{windows}"}


def build(icon: Path) -> None:
    command = [sys.executable, "-m", "PyInstaller", str(APP / "__main__.py")]
    command += ["--name", NAME, "--windowed", "--icon", str(icon)]
    command += ["--paths", str(ROOT / "src"), "--paths", str(ROOT)]
    command += ["--add-data", f"{APP / 'gui' / 'assets'}:ticket_assistant/gui/assets"]
    for module in FORBIDDEN + UNUSED_MODULES:
        command += ["--exclude-module", module]
    command += ["--distpath", str(BUNDLE.parent), "--workpath", str(WORK), "--specpath", str(WORK)]
    command += ["--noconfirm", "--clean", "--log-level", "WARN"]
    # --clean은 캐시도 비운다. 다른 프로젝트와 함께 쓰는 캐시를 지우지 않도록 따로 둔다.
    env = clean_environment() | {"PYINSTALLER_CONFIG_DIR": str(WORK / "cache")}
    subprocess.run(command, cwd=ROOT, env=env, check=True)  # noqa: S603 - 고정된 명령만 쓴다
    for pattern in UNUSED_FILES:
        for file in list(BUNDLE.rglob(pattern)):
            remove(file)


def shipped_packages() -> dict[str, Distribution]:
    """실행 파일에 들어가도 되는 패키지. 앱이 쓰는 라이브러리와 PyInstaller의 시작 코드뿐이다."""
    found = {"pyinstaller": distribution("pyinstaller")}
    waiting = ["ticket-assistant"]
    while waiting:
        name = waiting.pop()
        if name in found:
            continue
        found[name] = distribution(name)
        for text in found[name].requires or ():
            requirement = Requirement(text)
            if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
                waiting.append(canonicalize_name(requirement.name))
    del found["ticket-assistant"]
    return found


def verify_contents(packages: dict[str, Distribution]) -> None:
    names = pkg_archive_contents(str(PROGRAM))
    leaked = [name for name in names for bad in FORBIDDEN if f"{name}.".startswith(f"{bad}.")]
    if leaked:
        raise SystemExit(f"배포하면 안 되는 코드가 들어 있습니다: {', '.join(leaked)}")
    if "mock_server.catalog" not in names:
        raise SystemExit("연습하기 화면이 쓰는 모의 서버가 빠졌습니다.")
    owners = packages_distributions()
    included = {owner for name in names for owner in owners.get(name.split(".")[0], ())}
    unexpected = {canonicalize_name(owner) for owner in included} - packages.keys()
    if unexpected:
        raise SystemExit(f"쓰지 않는 패키지가 들어 있습니다: {', '.join(sorted(unexpected))}")


def license_files(package: Distribution) -> dict[Path, Path]:
    """패키지에 든 라이선스 파일. {모을 폴더 안의 위치: 원본}"""
    return {
        Path(*(part for part in file.parts[1:] if part != "licenses")): Path(
            str(package.locate_file(file))
        )
        for file in package.files or ()
        if any(word in file.name for word in LICENSE_NAMES)
    }


def copy_licenses(packages: dict[str, Distribution], folder: Path) -> None:
    """함께 배포하는 라이브러리의 라이선스 전문을 모으고, 앱과 함께 가야 하는 안내를 넣는다."""
    found = {name: license_files(package) for name, package in packages.items()}
    found["python"] = {Path("LICENSE.txt"): Path(sys.base_prefix) / "LICENSE.txt"}
    for extra in (path for path in EXTRA_LICENSES.iterdir() if path.is_dir()):
        for name in SHARED_LICENSES.get(extra.name, (extra.name,)):
            if name not in found:
                raise SystemExit(f"{extra}: 실행 파일에 들어가는 패키지의 이름이 아닙니다.")
            found[name] |= {Path(text.name): text for text in extra.iterdir()}
    for name, files in found.items():
        if not files:
            raise SystemExit(f"{name}의 라이선스 파일을 찾지 못했습니다.")
        for place, source in files.items():
            target = folder / "licenses" / name / place
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    shutil.copyfile(EXTRA_LICENSES / NOTICE, folder / NOTICE)


def self_check() -> bool:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        report = Path(folder) / "report.txt"
        command = [str(PROGRAM), "--self-check", str(report)]
        try:
            code = subprocess.run(  # noqa: S603 - 방금 만든 실행 파일만 돌린다
                command, cwd=folder, env=clean_environment(), timeout=CHECK_TIMEOUT, check=False
            ).returncode
            problem = f"종료 코드 {code}" if code else ""
        except subprocess.TimeoutExpired:
            problem = f"{CHECK_TIMEOUT}초 안에 끝나지 않아 멈췄습니다."
        text = report.read_text(encoding="utf-8") if report.exists() else "결과 파일이 없습니다."
    print(text.strip())
    if problem:
        print(f"\n만든 실행 파일이 자체 점검에 실패했습니다: {problem}")
    return not problem


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    # 켜져 있는 앱의 exe는 지워지지 않는다. exe부터 지워 보면, 예약을 기다리는 앱이 쓸 파일을
    # 지우기 전에 멈출 수 있다.
    remove(PROGRAM)
    remove(BUNDLE)
    WORK.mkdir(exist_ok=True)
    icon = WORK / "app.ico"
    make_icon(icon)
    packages = shipped_packages()
    print("실행 파일을 만드는 중입니다. 몇 분 걸립니다.", flush=True)
    build(icon)
    verify_contents(packages)
    copy_licenses(packages, BUNDLE)
    size = sum(file.stat().st_size for file in BUNDLE.rglob("*") if file.is_file())
    print(f"{PROGRAM} (폴더 전체 {size / 1_000_000:.0f}MB)\n", flush=True)
    return 0 if self_check() else 1


if __name__ == "__main__":
    sys.exit(main())
