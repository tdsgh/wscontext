"""The distiller: decision records from finished sessions and document sections.

Nothing on the hook path or in the capture worker imports this package. They start
`wscontext.distill.worker` by module name; the CLI calls `start`.
"""

from wscontext.config import Config
from wscontext.store.paths import StorePaths

WORKER = "wscontext.distill.worker"


def start(store: StorePaths, config: Config, ids: list[str] | None = None) -> bool:
    """Queue `ids` for distillation and start the worker. Without IDs it starts only when
    distillation is on. Returns whether a worker was started."""
    from wscontext.capture.worker import spawn_worker
    from wscontext.distill.worker import request

    if ids:
        request(store, config, ids)
    elif not config.distill.enabled:
        return False
    spawn_worker([str(store.root)], store.root, module=WORKER)
    return True
