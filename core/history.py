from __future__ import annotations

import copy
from typing import Generic, List, Optional, TypeVar


T = TypeVar("T")


class HistoryManager(Generic[T]):
    """Simple deep-copy Undo/Redo stack with bounded capacity."""

    def __init__(self, max_steps: int = 50) -> None:
        self._max_steps = max(2, int(max_steps))
        self._undo_stack: List[T] = []
        self._redo_stack: List[T] = []

    def push_state(self, current_state: T) -> None:
        """Save a snapshot of the state BEFORE applying a mutation."""
        self._undo_stack.append(copy.deepcopy(current_state))
        if len(self._undo_stack) > self._max_steps:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    def can_redo(self) -> bool:
        return len(self._redo_stack) > 0

    def undo(self, current_state: T) -> Optional[T]:
        if not self._undo_stack:
            return None
        self._redo_stack.append(copy.deepcopy(current_state))
        return copy.deepcopy(self._undo_stack.pop())

    def redo(self, current_state: T) -> Optional[T]:
        if not self._redo_stack:
            return None
        self._undo_stack.append(copy.deepcopy(current_state))
        return copy.deepcopy(self._redo_stack.pop())

    def clear(self) -> None:
        self._undo_stack.clear()
        self._redo_stack.clear()
