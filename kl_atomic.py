"""Small atomic status writes resilient to Windows readers/antivirus locks."""
import os
from pathlib import Path
import threading
import time


def write_text(path,text,encoding='utf-8'):
    path=Path(path)
    temporary=path.with_suffix(f'.{os.getpid()}.{threading.get_ident()}.tmp')
    temporary.write_text(text,encoding=encoding)
    try:
        for attempt in range(25):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                if attempt==24:raise
                time.sleep(.02)
    finally:
        try:temporary.unlink(missing_ok=True)
        except OSError:pass
