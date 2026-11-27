import logging
import os
import sys
import traceback
from tkinter import messagebox

from ui.main_window import run_app


def _setup_logging() -> None:
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sprite_merger.log")
    logging.basicConfig(
        filename=log_path,
        level=logging.ERROR,
        format="%(asctime)s [%(levelname)s] %(message)s",
        encoding="utf-8",
    )


def main() -> None:
    _setup_logging()
    try:
        run_app()
    except Exception:
        logging.error("Unhandled fatal error:\n%s", traceback.format_exc())
        try:
            messagebox.showerror(
                "Критическая ошибка",
                "Произошла непредвиденная ошибка. Подробности записаны в sprite_merger.log.",
            )
        except Exception:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()
