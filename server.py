#!/usr/bin/env python3
"""سرور استاتیک روی پورت ۸۰۱۳ — فقط کتابخانهٔ استاندارد؛ بدون pip."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import HTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse

PORT = 8013
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "html")
WEBHOOK_PATH = "/crm/gapify/webhook"
MAX_POST_BODY = 10 * 1024 * 1024

# آدرس پایهٔ API (مستند: Messages API → create a message)
DEFAULT_GAPIFY_API_BASE = "https://app.gapify.ai"
# متن پاسخ خودکار در گفتگو
DEFAULT_REPLY_TEXT = "به دستم رسید"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def _extract_account_and_conversation_ids(data: dict) -> tuple[int | None, int | None]:
    """از بدنهٔ وب‌هوک گپفای/چت‌ووت: conversation از id ریشه، account از اولین پیام."""
    conv_raw = data.get("id")
    conv_id: int | None
    try:
        conv_id = int(conv_raw) if conv_raw is not None else None
    except (TypeError, ValueError):
        conv_id = None

    acc_id: int | None = None
    messages = data.get("messages") or []
    if messages and isinstance(messages[0], dict):
        ar = messages[0].get("account_id")
        try:
            acc_id = int(ar) if ar is not None else None
        except (TypeError, ValueError):
            acc_id = None

    if acc_id is None:
        env_acc = os.environ.get("GAPIFY_ACCOUNT_ID", "").strip()
        if env_acc:
            try:
                acc_id = int(env_acc)
            except ValueError:
                logging.warning("GAPIFY_ACCOUNT_ID نامعتبر است: %s", env_acc)

    return acc_id, conv_id


def gapify_create_message(
    *,
    api_base: str,
    token: str,
    account_id: int,
    conversation_id: int,
    content: str,
) -> tuple[int, bytes]:
    """
    POST .../api/v1/accounts/{account_id}/conversations/{conversation_id}/messages
    همان الگوی Chatwoot / مستند Gapify Messages API.
    """
    base = api_base.rstrip("/")
    url = (
        f"{base}/api/v1/accounts/{account_id}/conversations/"
        f"{conversation_id}/messages"
    )
    payload = json.dumps(
        {"content": content, "content_type": "text",    "private": True},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "api-access-token": token,
        },
    )
    print(req.__dict__)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        logging.exception("Gapify API network error: %s", e)
        raise


def _webhook_event_allowed(data: dict) -> bool:
    """
    پیش‌فرض: فقط conversation_created تا با هر آپدیت گفتگو اسپم نشود.
    GAPIFY_WEBHOOK_EVENTS=*  → همهٔ رویدادها
    GAPIFY_WEBHOOK_EVENTS=conversation_created,message_created  → فقط این‌ها
    """
    raw = os.environ.get("GAPIFY_WEBHOOK_EVENTS")
    if raw is None:
        allowed = frozenset({"conversation_created"})
    else:
        s = raw.strip()
        if s == "*":
            return True
        allowed = frozenset(x.strip() for x in s.split(",") if x.strip())
    ev = data.get("event")
    if ev is None:
        return True
    ok = ev in allowed
    if not ok:
        logging.info("webhook نادیده گرفته شد | event=%s مجاز=%s", ev, sorted(allowed))
    return ok


def handle_gapify_webhook_payload(body_text: str) -> None:
    token = "EVikzLPJkf1eXWRSENZVajhM" #os.environ.get("GAPIFY_API_TOKEN", "").strip()
    api_base = os.environ.get("GAPIFY_API_BASE", DEFAULT_GAPIFY_API_BASE).strip() or DEFAULT_GAPIFY_API_BASE
    reply_text = os.environ.get("GAPIFY_REPLY_TEXT", DEFAULT_REPLY_TEXT)

    try:
        data = json.loads(body_text)
    except json.JSONDecodeError:
        logging.warning("webhook body JSON نبود؛ فقط لاگ شده است.")
        return

    if not isinstance(data, dict):
        logging.warning("webhook body باید آبجکت JSON باشد.")
        return

    if not _webhook_event_allowed(data):
        return

    account_id, conversation_id = _extract_account_and_conversation_ids(data)
    if not token:
        logging.warning(
            "GAPIFY_API_TOKEN تنظیم نشده؛ پیامی به API ارسال نمی‌شود. "
            "مثال: export GAPIFY_API_TOKEN=your_token"
        )
        return
    if account_id is None or conversation_id is None:
        logging.warning(
            "account_id یا conversation_id از بدنه استخراج نشد "
            "(account از messages[0].account_id یا GAPIFY_ACCOUNT_ID، "
            "conversation از id). payload keys=%s",
            list(data.keys())[:20],
        )
        return

    try:
        status, resp_body = gapify_create_message(
            api_base=api_base,
            token=token,
            account_id=account_id,
            conversation_id=conversation_id,
            content=reply_text,
        )
    except urllib.error.URLError as e:
        logging.error("Gapify create message failed | error=%s", e)
        return

    try:
        preview = resp_body.decode("utf-8", errors="replace")[:2000]
    except Exception as e:
        print(e)
        preview = repr(resp_body)

    if 200 <= status < 300:
        logging.info(
            "Gapify create message OK | account=%s conversation=%s | response=%s",
            account_id,
            conversation_id,
            preview,
        )
    else:
        logging.error(
            "Gapify create message failed | status=%s account=%s conversation=%s | response=%s",
            status,
            account_id,
            conversation_id,
            preview,
        )


class LoggingHandler(SimpleHTTPRequestHandler):
    """فایل‌های html/، GET /crm، و POST /crm/gapify/webhook (+ تماس به API گپفای)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def do_GET(self) -> None:
        if self._is_crm_path():
            self._serve_crm(send_body=True)
            return
        super().do_GET()

    def do_HEAD(self) -> None:
        if self._is_crm_path():
            self._serve_crm(send_body=False)
            return
        super().do_HEAD()

    def do_POST(self) -> None:
        if not self._is_webhook_path():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length > MAX_POST_BODY:
            self.send_response(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            self.end_headers()
            self.log_request(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, 0)
            return
        raw = self.rfile.read(length) if length else b""
        body_text = raw.decode("utf-8", errors="replace")
        logging.info(
            "webhook POST | client=%s | path=%s | headers=%s | body=%s",
            self.client_address[0] if self.client_address else "-",
            self.path,
            dict(self.headers),
            body_text,
        )

        handle_gapify_webhook_payload(body_text)

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Length", "0")
        self.end_headers()
        self.log_request(HTTPStatus.OK, 0)

    def _is_webhook_path(self) -> bool:
        p = urlparse(self.path).path.rstrip("/")
        return p == WEBHOOK_PATH

    def _is_crm_path(self) -> bool:
        p = urlparse(self.path).path
        return p == "/crm" or p == "/crm/"

    def _serve_crm(self, send_body: bool) -> None:
        payload = {"message": "Hello world"}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send_body:
            self.wfile.write(body)
        self.log_request(HTTPStatus.OK, len(body))

    def log_message(self, fmt: str, *args) -> None:
        client = self.client_address[0] if self.client_address else "-"
        line = fmt % args if args else fmt
        logging.info("%s | %s %s", client, self.requestline.strip(), line)


def main() -> None:
    if not os.path.isdir(ROOT):
        raise SystemExit(f"پوشهٔ html پیدا نشد: {ROOT}")
    server = HTTPServer(("0.0.0.0", PORT), LoggingHandler)
    logging.info("listening on 0.0.0.0:%s | root=%s", PORT, ROOT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("shutdown")
        server.shutdown()


if __name__ == "__main__":
    main()

