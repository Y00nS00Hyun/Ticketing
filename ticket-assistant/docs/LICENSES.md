# 라이선스

앱을 남에게 나눠 주거나 라이브러리를 바꿀 사람을 위한 문서다. 무엇이 어떤 조건으로 들어 있는지, 그때 무엇을 해야 하는지 적었다.

버전과 라이선스는 2026-12-30에 설치된 패키지의 정보와 동봉된 전문에서 확인했다. 법률 검토는 받지 않았다.

## 1. 이 프로젝트의 코드

라이선스를 아직 정하지 않았다. 정하기 전에는 다른 사람이 이 코드를 복사하거나 고쳐서 배포할 권리가 없다. 저장소를 공개하거나 앱을 남에게 주려면 먼저 정해야 한다.

## 2. 실행 파일에 들어가는 것

| 이름 | 버전 | 라이선스 | 하는 일 |
|---|---|---|---|
| Qt, PySide6, Shiboken6 | 6.12.1 | LGPL-3.0 | 화면. GPL이나 상용 조건으로도 받을 수 있지만 이 앱은 LGPL을 따른다 |
| Python | 3.12.16 | PSF-2.0 | 실행 환경. OpenSSL(Apache-2.0), libffi와 expat(MIT), SQLite(퍼블릭 도메인) 등이 함께 들어간다 |
| Playwright | 1.66.1 | Apache-2.0 | 브라우저 연결. Node.js 26.15.1(MIT), JavaScript 패키지 81개(MIT, ISC, BSD 등), libwebp(BSD-3-Clause)가 함께 들어간다 |
| OpenCV (opencv-python-headless) | 5.1.0.95 | Apache-2.0 | 좌석 인식. libjpeg-turbo, libpng, libtiff, OpenJPEG, protobuf 등이 함께 들어간다. 그 가운데 Intel IPP는 오픈소스가 아니며 고치거나 역분석할 수 없다(Intel Simplified Software License) |
| NumPy | 2.6.0 | BSD-3-Clause 등 | 좌석 인식. OpenBLAS(BSD-3-Clause)와 LLVM의 Fortran 실행 라이브러리(Apache-2.0, LLVM 예외 있음)가 함께 들어간다 |
| Pydantic | 2.14.4 | MIT | 저장하는 자료의 형식 검사 |
| pydantic-core | 2.50.5 | MIT | Pydantic이 쓴다 |
| annotated-types | 0.9.0 | MIT | Pydantic이 쓴다 |
| typing-inspection | 0.4.5 | MIT | Pydantic이 쓴다 |
| typing-extensions | 4.16.0 | PSF-2.0 | Pydantic이 쓴다 |
| greenlet | 3.5.6 | MIT, PSF-2.0 | Playwright가 쓴다 |
| PyInstaller의 시작 코드 | 6.22.3 | GPL-2.0 이상(배포 예외 있음), 일부 Apache-2.0 | 실행 파일을 켠다 |

Microsoft Visual C++ 실행 라이브러리(`VCRUNTIME140.dll` 등)도 들어간다. 조건은 Python의 `LICENSE.txt`에 있다.

NumPy의 `LICENSE.txt`에는 GCC 실행 라이브러리(GPL-3.0 이상, 배포 예외 있음)도 적혀 있지만, 이 버전의 DLL에서는 찾지 못했다.

### 전문이 있는 곳

실행 파일 옆 `licenses` 폴더에 패키지별로 들어 있다. `scripts/build.py`가 설치된 패키지에서 모은다. 전문이 하나도 없는 패키지가 있거나 앱이 쓰지 않는 패키지가 섞이면 빌드를 멈춘다. 패키지가 고지를 빠뜨린 부분까지 찾아 주지는 않는다. 지금 알고 있는 것은 3장 5번에 적었다.

패키지에 빠진 전문은 이 문서 옆 [licenses](licenses) 폴더에 패키지 이름으로 폴더를 만들어 두면 빌드가 함께 넣는다. 지금 있는 전문은 모두 Git for Windows에 들어 있던 사본이다.

- `qt/`: LGPL-3.0과 GPL-3.0. Qt 패키지에는 상용 라이선스 안내만 들어 있다. 이 폴더만 이름이 다르며, PySide6과 Shiboken6에 함께 들어간다.
- `python/`: OpenSSL, libffi, expat. Python의 `LICENSE.txt`에는 빠져 있다.

[NOTICE.txt](licenses/NOTICE.txt)는 실행 파일 바로 옆에 들어간다. Qt, PySide6, Shiboken6을 LGPL-3.0으로 쓴다는 안내와, libjpeg-turbo와 FreeType이 제품 설명에 넣으라고 한 문장이 적혀 있다.

### 들어가지 않는 것

- **브라우저(Chrome for Testing)**: 앱의 설정 화면이나 명령으로 설치할 때 Playwright가 따로 내려받는다.
- **FFmpeg(LGPL-2.1)**: OpenCV가 동영상을 읽을 때 쓰는 DLL이다. 앱은 동영상을 다루지 않아 빌드할 때 지운다.
- **Playwright의 녹화기와 기록 보기 화면**: 앱이 쓰지 않고, 안에 든 React, CodeMirror, xterm.js, zip.js, 글꼴 codicon의 고지도 빠져 있어 빌드할 때 지운다.
- **앱 화면의 글꼴**: Windows에 깔린 글꼴을 쓴다. 라이브러리 안에 든 글꼴은 함께 나가며 3장 5번에 적었다.

아이콘은 이 프로젝트에서 직접 그린 SVG이고, 알림음은 앱이 실행 중에 만든다. 따로 지킬 조건은 없다.

## 3. 나눠 줄 때 할 일

1. `dist/Ticket Assistant` 폴더를 `licenses` 폴더와 `NOTICE.txt`까지 통째로 준다. LGPL-3.0 안내는 앱을 줄 때마다 함께 가야 하므로, 내려받는 곳에만 적는 것으로는 모자란다(LGPL-3.0 4조).
2. 실행 파일을 하나로 합치지(one-file) 않는다. 받은 사람이 `_internal/PySide6`과 `_internal/shiboken6`의 파일을 자기가 고친 것으로 바꿀 수 있어야 한다. 두 패키지의 `__init__.py`는 exe 안에 묶여 있어 이렇게 바꿀 수 없다. 이것까지 바꾸게 하려면 앱 코드와 `scripts/build.py`를 함께 주어 다시 빌드할 수 있게 한다.
3. Qt, PySide6, Shiboken6 모두 같은 버전(6.12.1)의 소스를 받을 수 있게 한다. Qt의 소스는 공식 배포 서버 <https://download.qt.io>에, PySide6과 Shiboken6의 소스는 <https://code.qt.io/cgit/pyside/pyside-setup.git/>에 있다.
   - 내려받게 해 줄 때는 바로 옆에 소스 주소를 적는다. 남의 서버를 적어도 되지만, 거기서 계속 받을 수 있게 할 책임은 나눠 준 사람에게 있다.
   - USB 같은 매체로 줄 때는 소스를 함께 담거나, 소스를 주겠다는 약속을 글로 넣는다. 약속은 3년 이상, 그리고 앱을 지원하는 동안 유효해야 하고, 앱을 가진 사람이면 누구에게나 지켜야 한다(GPL-3.0 6조).
4. 앱의 이용 조건을 정해 함께 준다.
   - Qt, PySide6, Shiboken6을 고치는 것과, 고친 것을 디버깅하려고 앱을 역분석하는 것은 금지할 수 없다(LGPL-3.0 4조).
   - 역분석을 허용하는 글은 위의 경우로 좁혀 적는다. 함께 든 Intel IPP는 수정과 역분석을 금지하므로, 앱 전체를 역분석해도 된다고 적으면 그 조건과 어긋난다.
   - Microsoft 실행 라이브러리는 받는 사람도 Microsoft가 요구하는 만큼 보호하도록 조건에 넣어야 한다(Python의 `LICENSE.txt` 가운데 `Additional Conditions for this Windows binary build` 부분). Microsoft 조건의 주소는 NumPy의 `LICENSE.txt`에 있다.
5. 아래 것의 고지를 확인해 더한다. 라이브러리 안에 들어 있지만 `licenses` 폴더에는 고지가 없다. 전문을 구해 `docs/licenses` 아래 패키지 이름의 폴더(`qt`, `python`, `pydantic-core`, `playwright`, `opencv-python-headless`)에 넣고 다시 빌드한다. `dist`에 직접 넣은 파일은 다음 빌드 때 지워진다.
   - **Qt**: FreeType, HarfBuzz, libpng 등. 목록은 [Licenses Used in Qt](https://doc.qt.io/qt-6/licenses-used-in-qt.html)에 있다.
   - **Python**: libmpdec 등. 목록은 [History and License](https://docs.python.org/3.12/license.html)에 있다.
   - **pydantic-core**: 함께 컴파일된 Rust 라이브러리(pyo3, regex, url, ICU4X 등). 목록은 설치된 패키지의 `pydantic_core-2.50.5.dist-info/sboms/pydantic-core.cyclonedx.json`에 있다.
   - **Playwright**: `lib/coreBundle.js`의 pixelmatch, proper-lockfile, extract-zip. `lib/utilsBundle.js`의 proxy-agent-negotiate 1.1.0(함께 든 고지에 전문을 찾지 못했다고 적혀 있다).
   - **OpenCV**: `cv2.pyd`의 HarfBuzz와 글꼴 Rubik(SIL OFL-1.1).

이 문서를 쓸 때 위의 외부 주소는 열어 보지 못했다.

## 4. 개발할 때만 쓰는 것

실행 파일에는 들어가지 않는다.

| 이름 | 버전 | 라이선스 | 하는 일 |
|---|---|---|---|
| PyInstaller | 6.22.3 | GPL-2.0 이상(배포 예외 있음) | 실행 파일 만들기 |
| pytest | 9.2.0 | MIT | 시험 |
| pytest-asyncio | 1.5.0 | Apache-2.0 | 시험 |
| pytest-qt | 4.5.0 | MIT | 화면 시험 |
| Ruff | 0.17.8 | MIT | 코드 검사 |

위 도구가 다시 쓰는 것은 다음과 같다.

- **MIT**: altgraph 0.17.5, iniconfig 2.3.1, pefile 2024.8.26, pluggy 1.7.0, setuptools 84.2.1
- **BSD**: colorama 0.4.6, Pygments 2.21.1, pywin32-ctypes 0.2.3
- **Apache-2.0 또는 BSD-2-Clause**: packaging 26.4
- **GPL-2.0 이상, 실행 파일에 들어가는 부분은 Apache-2.0**: pyinstaller-hooks-contrib 2026.11

## 5. 라이브러리를 바꿀 때

1. `uv run python scripts/build.py`를 돌린다. 새 패키지의 전문을 찾지 못하면 여기서 멈춘다.
2. 새 버전의 라이선스가 그대로인지 `licenses` 폴더에서 확인하고 위의 표를 고친다.
3. 3장 3번의 버전과 5번의 목록을 새 버전으로 다시 확인한다. 이 부분은 빌드가 알려 주지 않는다. 다른 라이브러리로 바꿨다면 그 라이선스가 요구하는 일을 3장에 더한다.
