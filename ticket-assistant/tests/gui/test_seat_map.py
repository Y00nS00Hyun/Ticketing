"""좌석 배치도와 좌석 선호 화면."""

import numpy as np
import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QFileDialog

from tests.gui.desk import Desk, buttons, click
from tests.vision.synthetic import Spec, render
from ticket_assistant.gui.seat_view import from_qimage, to_qimage
from ticket_assistant.models import NormalizedRect, ReservationType, SeatPreferences, StageSide
from ticket_assistant.vision import SeatStatus

CONCERT = {"reservation_type": ReservationType.SEAT_BASED}


@pytest.fixture(scope="module")
def drawing():
    return render(Spec())


@pytest.fixture
def page(desk):
    desk.window.go_to("seat_map")
    return desk.window.seat_map


@pytest.fixture
def settle(page, qtbot):
    """동작을 하고 분석이 끝날 때까지 기다린다."""

    def run(action):
        with qtbot.waitSignal(page.analyzer.finished, timeout=10_000):
            action()
        return page.result

    return run


def boxes(page) -> dict[str, QComboBox]:
    """좌석 색상마다 있는 '색의 뜻' 상자."""
    return {
        box.accessibleName(): box
        for box in page.findChildren(QComboBox)
        if box.accessibleName().endswith("좌석의 뜻") and not box.isHidden()
    }


def test_seats_are_found_and_recommended(page, settle, drawing):
    assert not page.save_button.isEnabled()
    result = settle(lambda: page.load(drawing.image))
    total, free = len(drawing.centers), int(drawing.free.sum())
    assert f"좌석 {total:,}개를 찾았고 {free:,}개가 예매 가능" in page._summary.text()
    assert page.choices.count() == 5
    assert all(len(choice.seats) == 2 for choice in result.choices)
    assert page.choices.item(0).text().startswith("1. 2구역")
    assert page.save_button.isEnabled()


def test_number_of_people_changes_the_recommendation(desk, page, settle, drawing):
    settle(lambda: page.load(drawing.image))
    result = settle(lambda: page.party.setValue(4))
    assert all(len(choice.seats) == 4 for choice in result.choices)
    assert not result.fresh_image
    assert desk.repository.load_settings().party_size == 4


def test_correcting_the_meaning_of_a_color(page, settle, drawing):
    before = settle(lambda: page.load(drawing.image))
    shown = boxes(page)
    grey = next(box for name, box in shown.items() if "회색" in name)
    color = next(box for name, box in shown.items() if "회색" not in name)
    count = next(c.count for c in before.seat_map.colors if c.status is SeatStatus.AVAILABLE)

    def mean(box, status):
        return settle(lambda: box.setCurrentIndex(box.findData(status)))

    taken = mean(color, SeatStatus.UNAVAILABLE)
    assert len(taken.seat_map.available) == len(before.seat_map.available) - count
    assert len(taken.seat_map.seats) == len(before.seat_map.seats)

    # 분석할 때마다 상자를 새로 만들므로 다시 찾는다.
    grey = next(box for name, box in boxes(page).items() if "회색" in name)
    sold = len(before.seat_map.seats) - len(before.seat_map.available)
    opened = mean(grey, SeatStatus.AVAILABLE)
    assert len(opened.seat_map.available) == len(taken.seat_map.available) + sold

    grey = next(box for name, box in boxes(page).items() if "회색" in name)
    without = mean(grey, SeatStatus.IGNORED)
    assert len(without.seat_map.seats) == len(before.seat_map.seats) - sold


def drag(view, start: tuple[float, float], end: tuple[float, float]) -> None:
    """그림 위의 비율 좌표로 끈다."""
    full = view.scene().sceneRect()
    points = [
        view.mapFromScene(QPointF(x * full.width(), y * full.height())) for x, y in (start, end)
    ]
    left = Qt.MouseButton.LeftButton
    QTest.mousePress(view.viewport(), left, pos=points[0])
    QTest.mouseMove(view.viewport(), points[1])
    QTest.mouseRelease(view.viewport(), left, pos=points[1])


def test_drawing_a_preferred_area(desk, page, settle, drawing):
    settle(lambda: page.load(drawing.image))
    click(page, "선호 구역 그리기")
    result = settle(lambda: drag(page.view, (0.70, 0.25), (0.98, 0.90)))
    area = desk.context.seat_preferences()[0].preferred_area
    assert area is not None
    assert (area.left, area.top) == pytest.approx((0.70, 0.25), abs=0.01)
    assert not page.area_button.isChecked()
    width = result.seat_map.width
    best = result.choices[0]
    assert all(area.left <= seat.x / width <= area.right for seat in best.seats)
    settle(lambda: click(page, "구역 지우기"))
    assert desk.context.seat_preferences()[0].preferred_area is None


@pytest.mark.parametrize("way", ["paste-image", "paste-file", "drop-file", "drop-image", "open"])
def test_ways_to_bring_in_a_picture(page, settle, drawing, tmp_path, monkeypatch, way):
    picture = to_qimage(drawing.image)
    file = tmp_path / "좌석 배치도.png"
    assert picture.save(str(file))
    data = QMimeData()
    if way.endswith("file"):
        data.setUrls([QUrl.fromLocalFile(str(file))])
    else:
        data.setImageData(picture)

    def bring():
        if way == "open":
            monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(file), ""))
            click(page, "파일 열기")
        elif way.startswith("paste"):
            QApplication.clipboard().setMimeData(data)
            click(page, "붙여넣기")
        else:
            page.view.dropEvent(
                QDropEvent(
                    QPointF(5, 5),
                    Qt.DropAction.CopyAction,
                    data,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )

    assert len(settle(bring).seat_map.seats) == len(drawing.centers)


def test_paste_key_works_right_after_choosing_the_page(desk, qtbot, drawing):
    """화면을 목록에서 고르면 포커스가 목록에 남는다. 그때도 Ctrl+V를 들어야 한다."""
    nav, analyzer = desk.window.nav, desk.window.seat_map.analyzer
    paste = (Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    QApplication.clipboard().setImage(to_qimage(drawing.image))
    with qtbot.assertNotEmitted(analyzer.busy_changed, wait=100):
        QTest.keyClick(nav, *paste)  # 다른 화면에서는 듣지 않는다
    item = nav.item(list(desk.window.pages).index("seat_map"))
    spot = nav.visualItemRect(item).center()
    QTest.mouseClick(nav.viewport(), Qt.MouseButton.LeftButton, pos=spot)
    assert desk.window.seat_map.isVisible()
    assert nav.hasFocus()
    with qtbot.waitSignal(analyzer.finished, timeout=10_000):
        QTest.keyClick(nav, *paste)


def test_pasting_without_a_picture_is_explained(desk, page):
    QApplication.clipboard().setText("그림이 아님")
    click(page, "붙여넣기")
    assert "클립보드에 그림이 없습니다" in desk.window.notice.text


def test_broken_file_is_explained(desk, page, qtbot, tmp_path):
    file = tmp_path / "깨진 그림.png"
    file.write_text("그림이 아님", encoding="utf-8")
    page.load(file)
    qtbot.waitUntil(desk.window.notice.isVisible)
    assert page.result is None
    assert page._busy.isHidden()
    assert not page.save_button.isEnabled()


def test_picture_without_seats_is_explained(page, settle):
    settle(lambda: page.load(np.full((300, 400, 3), 255, np.uint8)))
    assert "좌석을 찾지 못했습니다" in page._summary.text()
    assert page.choices.count() == 0


def test_marked_picture_is_saved_in_full_size(page, settle, drawing, tmp_path, monkeypatch):
    settle(lambda: page.load(drawing.image))
    file = tmp_path / "추천 좌석.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(file), ""))
    click(page, "표시한 그림 저장")
    saved = from_qimage(QImage(str(file)))
    assert saved.shape == drawing.image.shape
    changed = (saved != drawing.image).any(axis=2)
    assert 0 < changed.mean() < 0.2, "좌석을 가리지 않으면서 표시만 더해야 한다"


def test_choosing_a_recommendation_marks_it(page, settle, drawing):
    settle(lambda: page.load(drawing.image))
    page.choices.setCurrentRow(2)
    assert page.view._overlay._focus == 2


def test_transparent_picture_gets_a_white_background():
    picture = QImage(4, 3, QImage.Format.Format_ARGB32)
    picture.fill(Qt.GlobalColor.transparent)
    assert (from_qimage(picture) == 255).all()


# 좌석 선호 -------------------------------------------------------------------


def test_sliders_are_saved_as_the_default(desk, qtbot):
    page = desk.window.preferences
    page.sliders["weight_aisle"].setValue(80)
    page.party.setValue(3)
    page.adjacent.setChecked(False)
    page.side.setCurrentIndex(page.side.findData(StageSide.LEFT))
    qtbot.waitUntil(lambda: desk.context.settings.party_size == 3)
    saved = desk.repository.load_settings().seat_preferences
    assert (saved.weight_aisle, saved.require_adjacent) == (80, False)
    assert saved.stage_side is StageSide.LEFT
    # 배치도 화면의 같은 조건도 함께 바뀐다.
    assert desk.window.seat_map.party.value() == 3
    assert desk.window.seat_map.side.currentData() == StageSide.LEFT


def test_one_plan_can_have_its_own_preferences(desk, qtbot):
    plan = desk.plan(**CONCERT, party_size=2)
    page = desk.window.preferences
    page.target.setCurrentIndex(page.target.findData(plan.id))
    page.sliders["weight_center"].setValue(11)
    qtbot.waitUntil(lambda: desk.repository.plan(plan.id).seat_preferences.weight_center == 11)
    assert desk.context.settings.seat_preferences.weight_center == SeatPreferences().weight_center
    # 두 화면은 같은 예약을 가리킨다.
    assert desk.window.seat_map.target.currentData() == plan.id
    desk.context.delete_plan(plan.id)
    assert page.target.currentIndex() == 0
    assert page.sliders["weight_center"].value() == SeatPreferences().weight_center


def test_grade_colors_come_from_the_analysed_picture(desk, page, settle, qtbot, drawing):
    result = settle(lambda: page.load(drawing.image))
    grades = desk.window.preferences.grades
    free = [c.color for c in result.seat_map.colors if c.status is SeatStatus.AVAILABLE]
    assert [grades.item(i).data(Qt.ItemDataRole.UserRole) for i in range(grades.count())] == free
    for index in (0, 1):
        grades.item(index).setCheckState(Qt.CheckState.Checked)
    grades.setCurrentRow(1)
    desk.window.go_to("preferences")
    click(desk.window.preferences, "위로")
    qtbot.waitUntil(lambda: desk.context.seat_preferences()[0].grade_priority == (free[1], free[0]))


def test_drawn_area_can_be_removed_from_preferences(desk):
    area = NormalizedRect(left=0.1, top=0.1, right=0.5, bottom=0.5)
    desk.context.save_seat_preferences(SeatPreferences(preferred_area=area), 2)
    desk.window.go_to("preferences")
    click(desk.window.preferences, "선호 구역 지우기")
    assert desk.context.seat_preferences()[0].preferred_area is None
    assert not buttons(desk.window.preferences)["선호 구역 지우기"].isEnabled()


def test_change_made_just_before_switching_stays_with_its_plan(desk):
    """변경은 잠시 모았다가 저장한다. 그 사이 다른 예약을 골라도 섞이지 않는다."""
    first, second = desk.plan(**CONCERT), desk.plan(**CONCERT)
    page = desk.window.preferences
    desk.context.set_seat_target(first.id)
    page.sliders["weight_center"].setValue(11)
    desk.context.set_seat_target(second.id)
    assert page.sliders["weight_center"].value() == SeatPreferences().weight_center
    saved = [desk.repository.plan(p.id).seat_preferences.weight_center for p in (first, second)]
    assert saved == [11, SeatPreferences().weight_center]


def test_change_to_a_deleted_plan_does_not_touch_the_default(desk):
    plan = desk.plan(**CONCERT)
    desk.context.set_seat_target(plan.id)
    desk.window.preferences.sliders["weight_center"].setValue(11)
    desk.context.delete_plan(plan.id)
    assert desk.repository.load_settings().seat_preferences == SeatPreferences()


def test_change_made_just_before_closing_is_kept(tmp_path, qapp):
    desk = Desk(tmp_path)
    desk.window.preferences.sliders["weight_aisle"].setValue(66)
    assert desk.close()
    assert desk.repository.load_settings().seat_preferences.weight_aisle == 66
