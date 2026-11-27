from __future__ import annotations

from collections import OrderedDict
import os
import threading
from typing import Tuple
from PIL import Image


class SpriteImageCache:
    """Thread-safe LRU cache for decoded RGBA sprite sheets with mtime validation."""

    def __init__(self, max_items: int = 32) -> None:
        self._max_items = max(1, int(max_items))
        self._lock = threading.RLock()
        self._cache: OrderedDict[Tuple[str, int, int], Image.Image] = OrderedDict()

    @staticmethod
    def _file_key(path: str) -> Tuple[str, int, int]:
        abs_path = os.path.abspath(path)
        st = os.stat(abs_path)
        return (abs_path, st.st_mtime_ns, st.st_size)

    def get(self, path: str) -> Image.Image:
        """Return a cached RGBA PIL.Image, reloading if the file changed on disk."""
        key = self._file_key(path)
        with self._lock:
            img = self._cache.get(key)
            if img is not None:
                self._cache.move_to_end(key)
                return img

        # Load outside the lock so concurrent callers aren't blocked by disk I/O
        with Image.open(path) as raw:
            loaded = raw.convert("RGBA")

        with self._lock:
            # Remove stale entries for the same path
            abs_path = key[0]
            stale_keys = [k for k in self._cache if k[0] == abs_path and k != key]
            for sk in stale_keys:
                old = self._cache.pop(sk, None)
                if old is not None:
                    try:
                        old.close()
                    except Exception:
                        pass

            self._cache[key] = loaded
            self._cache.move_to_end(key)

            while len(self._cache) > self._max_items:
                _, evicted = self._cache.popitem(last=False)
                try:
                    evicted.close()
                except Exception:
                    pass

            return loaded

    def clear(self) -> None:
        with self._lock:
            for img in self._cache.values():
                try:
                    img.close()
                except Exception:
                    pass
            self._cache.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._cache)
