"""창을 띄우는 시험. 화면에 보이지 않게(offscreen) 돌린다."""

import os
import sys

# QApplication을 만들기 전에 정해야 한다.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ["WINDIR"], "Fonts"))
