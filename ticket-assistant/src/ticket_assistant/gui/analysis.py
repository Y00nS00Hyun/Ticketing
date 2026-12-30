"""배치도 분석을 GUI 스레드 밖에서 돌린다."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal

from ticket_assistant.models import SeatPreferences, StageSide
from ticket_assistant.vision import (
    ImageLoadError,
    Recommendation,
    SeatDetector,
    SeatMap,
    SeatRanker,
    SeatStatus,
    load_image,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AnalysisResult:
    image: np.ndarray
    seat_map: SeatMap
    choices: tuple[Recommendation, ...]
    fresh_image: bool
    """새 이미지를 연 결과인지. 조건만 바꿔 다시 계산했으면 False."""


class SeatAnalyzer(QObject):
    """요청이 겹치면 마지막 것의 결과만 알린다."""

    finished = Signal(object)
    failed = Signal(str)
    busy_changed = Signal(bool)
    _done = Signal(int, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="seat-analysis")
        self._latest = 0
        self._closed = False
        self._image: np.ndarray | None = None
        self._map: SeatMap | None = None
        self._map_key: object = None
        self._done.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    def close(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    def analyse(
        self,
        source: np.ndarray | Path | None,
        statuses: Mapping[str, SeatStatus],
        preferences: SeatPreferences,
        party_size: int,
    ) -> None:
        """source가 None이면 지금 이미지를 조건만 바꿔 다시 본다."""
        if self._closed:
            return
        self._latest += 1
        ticket = self._latest
        self.busy_changed.emit(True)
        self._pool.submit(self._work, ticket, source, dict(statuses), preferences, party_size)

    def _work(
        self,
        ticket: int,
        source: np.ndarray | Path | None,
        statuses: dict[str, SeatStatus],
        preferences: SeatPreferences,
        party_size: int,
    ) -> None:
        """작업 스레드에서 돈다. 스레드가 하나뿐이라 저장해 둔 이미지를 잠글 필요가 없다."""
        if ticket != self._latest and source is None:
            return
        try:
            if source is not None:
                self._image = load_image(source) if isinstance(source, Path) else source
                self._map_key = None
            if self._image is None:
                return
            key = (preferences.stage_side, tuple(sorted(statuses.items())))
            if self._map is None or self._map_key != key:
                self._map = self._detect(self._image, statuses, preferences.stage_side)
                self._map_key = key
            choices = SeatRanker().rank(self._map, preferences, party_size)
            result: object = AnalysisResult(
                self._image, self._map, tuple(choices), source is not None
            )
        except ImageLoadError as error:
            result = str(error)
        except Exception:
            logger.exception("배치도 분석 중 오류")
            result = "배치도를 분석하지 못했습니다. 실행 로그를 확인해 주세요."
        self._done.emit(ticket, result)

    @staticmethod
    def _detect(image: np.ndarray, statuses: dict[str, SeatStatus], side: StageSide) -> SeatMap:
        return SeatDetector().detect(image, statuses=statuses, stage_side=side)

    def _finish(self, ticket: int, result: object) -> None:
        if ticket != self._latest:
            return
        self.busy_changed.emit(False)
        if isinstance(result, AnalysisResult):
            self.finished.emit(result)
        else:
            self.failed.emit(str(result))
