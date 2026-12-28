"""Non-modal S3 transfer progress and credential-recovery coordination."""

from copy import deepcopy

from PyQt6 import sip
from PyQt6.QtCore import QEventLoop
from PyQt6.QtWidgets import QMessageBox

from ..aws.s3 import friendly_s3_error
from ..constants import strings


def run_transfer(
    widget,
    op,
    title,
    worker_factory,
    dialog_factory,
    client_factory,
    on_finished=None,
    synchronous=False,
    retrying=False,
    client=None,
    context=None,
):
    op = deepcopy(op)
    context = context or (widget._profile, widget._region)
    worker = worker_factory(client if client is not None else widget._s3, op, threads=widget._threads())
    dialog = dialog_factory(title, widget)
    dialog.setModal(False)
    widget._workers.append(worker)
    state = {"done": False, "summary": None, "cancelled": False}
    loop = QEventLoop() if synchronous else None

    def close_dialog():
        if not sip.isdeleted(dialog):
            dialog.accept()

    def finish(summary):
        state.update(done=True, summary=summary)
        close_dialog()
        if on_finished is not None and not sip.isdeleted(widget):
            on_finished(summary)
        if loop is not None:
            loop.quit()

    def report_failure(error):
        widget._app._show_non_modal_message(
            strings.S3,
            friendly_s3_error(error),
            icon=QMessageBox.Icon.Critical,
            detailed_text=str(error),
        )
        finish(None)

    def retry():
        try:
            if sip.isdeleted(widget) or getattr(widget._app, "_is_shutting_down", False) is True:
                finish(None)
                return
            fresh = client_factory(*context)
            if (widget._profile, widget._region) == context:
                widget._s3 = fresh
            run_transfer(
                widget,
                op,
                title,
                worker_factory,
                dialog_factory,
                client_factory,
                on_finished=finish,
                retrying=True,
                client=fresh,
                context=context,
            )
        except Exception as error:
            report_failure(error)

    def failed(error):
        close_dialog()
        if (
            not state["cancelled"]
            and not retrying
            and widget._app._handle_auth_error(
                error,
                retry=retry,
                on_error=report_failure,
                context=context,
            )
        ):
            return
        report_failure(error)

    def release():
        if worker in widget._workers:
            widget._workers.remove(worker)
        worker.deleteLater()
        if not sip.isdeleted(dialog):
            dialog.deleteLater()

    worker.progress.connect(dialog.update_progress)
    worker.file_done.connect(dialog.set_current)
    worker.completed.connect(finish)
    worker.failed.connect(failed)
    worker.finished.connect(release)
    dialog.cancelled.connect(lambda: state.update(cancelled=True))
    dialog.cancelled.connect(worker.cancel)
    dialog.show()
    worker.start()
    if loop is not None and not state["done"]:
        loop.exec()
    return state["summary"]
