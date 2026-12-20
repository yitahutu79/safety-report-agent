"""Commercial checkout channels. Credentials and static collection codes stay on the server."""
import io
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from .enterprise_security import Forbidden


class NativePay:
    def __init__(self):
        from wechatpayv3 import WeChatPay, WeChatPayType

        env = os.environ
        self.app = env["WX_APP_ID"]
        self.merchant = env["WX_MCH_ID"]
        self.key_id = env["WX_PUBLIC_KEY_ID"]
        notify = env["WX_NOTIFY_URL"]
        if not notify.startswith("https://") or not notify.endswith("/api/payment/wechat/notify"):
            raise ValueError("请配置微信 HTTPS 通知地址")
        self.client = WeChatPay(
            wechatpay_type=WeChatPayType.NATIVE, mchid=self.merchant, appid=self.app,
            private_key=Path(env["WX_PRIVATE_KEY_FILE"]).read_text(),
            cert_serial_no=env["WX_CERT_SERIAL"],
            apiv3_key=Path(env["WX_API_V3_KEY_FILE"]).read_text().strip(),
            notify_url=notify, timeout=15,
            public_key=Path(env["WX_PUBLIC_KEY_FILE"]).read_text(),
            public_key_id=self.key_id,
        )

    def checkout(self, order):
        import qrcode

        try:
            status, raw = self.client.pay(
                description="安全生产知识库订阅", out_trade_no=order["id"],
                amount={"total": order["amount_cents"], "currency": "CNY"},
                time_expire=datetime.fromtimestamp(order["expires"], timezone.utc).isoformat(timespec="seconds"),
            )
            url = json.loads(raw)["code_url"]
            if status != 200 or not url.startswith("weixin://wxpay/bizpayurl?"):
                raise ValueError()
            buf = io.BytesIO()
            qrcode.make(url).save(buf, format="PNG")
            return buf.getvalue()
        except Exception as exc:
            raise ValueError("微信下单未成功，请核对商户配置和订单状态，已付款请勿重复支付") from exc

    def notify(self, store, headers, body):
        try:
            if (headers["Wechatpay-Serial"] != self.key_id
                    or abs(time.time() - int(headers["Wechatpay-Timestamp"])) > 300):
                raise ValueError()
            event = self.client.callback(headers, body)
            data = event["resource"]
            amount = data["amount"]
            if (event["event_type"] != "TRANSACTION.SUCCESS" or data["trade_state"] != "SUCCESS"
                    or data["trade_type"] != "NATIVE" or data["appid"] != self.app
                    or data["mchid"] != self.merchant or amount["currency"] != "CNY"
                    or type(amount["total"]) is not int or not data["transaction_id"].isdigit()):
                raise ValueError()
        except Exception as exc:
            raise Forbidden("微信通知验签或交易信息核对失败") from exc
        return store.settle(data["out_trade_no"], data["transaction_id"], amount["total"], "wechat")


def manual_codes():
    from PIL import Image

    codes = {}
    for channel in ("manual_wechat", "manual_alipay"):
        path = os.getenv(channel.upper() + "_QR_FILE")
        if path:
            with Image.open(path, formats=["PNG", "JPEG"]) as image:
                if max(image.size) > 3072:
                    raise ValueError("收款码最长边不能超过 3072 像素")
                buf = io.BytesIO()
                image.convert("RGB").save(buf, format="PNG")
                codes[channel] = buf.getvalue()
    return codes
