"""Versioned packages, snapshot orders and idempotent provider-confirmed renewals."""

import base64, json, secrets, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from .enterprise_security import Forbidden
from .enterprise_accounts import PENDING_ACTIVATION


def install_billing(store):
    with store.connect() as c:
        if "annual_price_cents" not in {
            r["name"] for r in c.execute("PRAGMA table_info(plans)")
        }:
            c.execute(
                "ALTER TABLE plans ADD COLUMN annual_price_cents INTEGER NOT NULL DEFAULT 0"
            )
            c.execute(
                "ALTER TABLE plans ADD COLUMN entitlements TEXT NOT NULL DEFAULT '{}'"
            )
            c.execute("ALTER TABLE plans ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
        c.executescript("""
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,plan_id TEXT NOT NULL,period TEXT NOT NULL,amount_cents INTEGER NOT NULL,days INTEGER NOT NULL,entitlements TEXT NOT NULL,status TEXT NOT NULL,trade_no TEXT UNIQUE,created REAL NOT NULL,paid_at REAL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS subscriptions(user_id TEXT PRIMARY KEY,plan_id TEXT NOT NULL,expires REAL NOT NULL,entitlements TEXT NOT NULL);
""")
        columns = {r["name"] for r in c.execute("PRAGMA table_info(orders)")}
        for field in ("channel", "payment_note", "review_note", "reviewer"):
            if field not in columns:
                c.execute(f"ALTER TABLE orders ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
        c.execute("CREATE INDEX IF NOT EXISTS orders_expiry ON orders(expires) WHERE status='pending'")
        c.execute(
            "INSERT OR IGNORE INTO plans(id,name,price_cents,days,annual_price_cents,entitlements) VALUES('basic','基础版',5000,30,50000,?)",
            (
                json.dumps(
                    {
                        "classifications": ["public_regulation"],
                        "daily_questions": 50,
                        "daily_downloads": 20,
                        "seats": 1,
                    }
                ),
            ),
        )
        if store.realm == "commercial":
            c.executemany(
                """INSERT OR IGNORE INTO plans
                   (id,name,price_cents,days,annual_price_cents,entitlements,active)
                   VALUES(?,?,0,30,0,'{}',0)""",
                [("professional", "专业版"), ("enterprise", "企业多账号版")],
            )


class AlipayGateway:
    """Official SDK creates checkout; cryptography verifies RSA2 callback strictly."""

    def __init__(
        self,
        app_id,
        private_key_file,
        public_key_file,
        seller_id,
        notify_url,
        sandbox=True,
    ):
        if not app_id or not seller_id:
            raise ValueError("支付宝商户配置不完整")
        if urlsplit(notify_url).scheme != "https":
            raise ValueError("支付回调必须使用HTTPS")
        self.app_id = app_id
        self.seller_id = seller_id
        self.notify_url = notify_url
        self.private = (
            serialization.load_pem_private_key(
                Path(private_key_file).read_bytes(), password=None
            )
            .private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
            .decode()
        )
        self.public = Path(public_key_file).read_bytes()
        self.sandbox = sandbox

    def checkout(self, order):
        from alipay.aop.api.AlipayClientConfig import AlipayClientConfig
        from alipay.aop.api.DefaultAlipayClient import DefaultAlipayClient
        from alipay.aop.api.domain.AlipayTradePagePayModel import (
            AlipayTradePagePayModel,
        )
        from alipay.aop.api.request.AlipayTradePagePayRequest import (
            AlipayTradePagePayRequest,
        )

        config = AlipayClientConfig(sandbox_debug=self.sandbox)
        config.app_id = self.app_id
        config.app_private_key = self.private
        config.sign_type = "RSA2"
        model = AlipayTradePagePayModel()
        model.out_trade_no = order["id"]
        model.total_amount = f"{Decimal(order['amount_cents']) / 100:.2f}"
        model.subject = "安全生产法规知识库订阅"
        model.product_code = "FAST_INSTANT_TRADE_PAY"
        from datetime import datetime, timezone, timedelta
        model.time_expire = datetime.fromtimestamp(
            order["expires"], timezone(timedelta(hours=8))
        ).strftime("%Y-%m-%d %H:%M:%S")
        request = AlipayTradePagePayRequest(biz_model=model)
        request.notify_url = self.notify_url
        return DefaultAlipayClient(alipay_client_config=config).page_execute(
            request, http_method="GET"
        )

    def verify(self, params):
        if (
            params.get("sign_type") != "RSA2"
            or params.get("app_id") != self.app_id
            or params.get("seller_id") != self.seller_id
        ):
            raise Forbidden("支付通知来源不匹配")
        signature = base64.b64decode(params.get("sign", ""), validate=True)
        content = "&".join(
            f"{k}={v}"
            for k, v in sorted(params.items())
            if k not in {"sign", "sign_type"} and v != ""
        )
        key = serialization.load_pem_public_key(self.public)
        try:
            key.verify(signature, content.encode(), padding.PKCS1v15(), hashes.SHA256())
        except Exception as e:
            raise Forbidden("支付通知签名无效") from e
        return True


class BillingMixin:
    def billing_statistics(self, connection, now):
        row = connection.execute(
            """WITH paid_accounts AS (
                   SELECT user_id, COUNT(*) AS orders, SUM(amount_cents) AS amount
                   FROM orders WHERE status='paid' GROUP BY user_id
               )
               SELECT COUNT(*) AS paid_customers,
                      COALESCE(SUM(p.orders),0) AS paid_orders,
                      COALESCE(SUM(p.orders-1),0) AS renewal_orders,
                      COALESCE(SUM(p.amount),0) AS paid_amount_cents,
                      COUNT(CASE WHEN u.disabled=0 AND s.expires>:now
                                      AND (u.expires=0 OR u.expires>:now)
                                 THEN 1 END) AS active_customers,
                      COUNT(CASE WHEN s.expires<=:now OR (u.expires>0 AND u.expires<=:now)
                                 THEN 1 END) AS expired_customers
               FROM paid_accounts p
               LEFT JOIN users u ON u.id=p.user_id
               LEFT JOIN subscriptions s ON s.user_id=p.user_id""",
            {"now": now},
        ).fetchone()
        return dict(row)

    def plans(self, u):
        with self.connect() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM plans ORDER BY price_cents"
                    if u["role"] == "superadmin"
                    else "SELECT * FROM plans WHERE active=1 ORDER BY price_cents"
                )
            ]
        return [{**r, "entitlements": json.loads(r["entitlements"])} for r in rows]

    def save_plan(self, u, values):
        self.admin(u)
        pid = str(values["id"])
        name = str(values["name"])
        price = int(values["price_cents"])
        annual = int(values.get("annual_price_cents", price * 10))
        days = int(values.get("days", 30))
        rights = values.get("entitlements", {})
        if (
            not pid
            or len(pid) > 80
            or not name
            or not 0 <= price <= 100000000
            or not 0 <= annual <= 100000000
            or not 1 <= days <= 3660
        ):
            raise ValueError("套餐参数无效")
        if not isinstance(rights, dict) or not set(rights) <= {
            "classifications",
            "categories",
            "daily_questions",
            "daily_downloads",
            "seats",
        }:
            raise ValueError("套餐权限字段无效")
        if any(
            not isinstance(rights.get(k, 0), int) or not 0 <= rights.get(k, 0) <= 100000
            for k in ("daily_questions", "daily_downloads", "seats")
        ):
            raise ValueError("套餐额度无效")
        for k in ("classifications", "categories"):
            if k in rights and (
                not isinstance(rights[k], list)
                or any(not isinstance(x, str) for x in rights[k])
            ):
                raise ValueError("套餐范围应为列表")
        if self.realm == "commercial" and set(
            rights.get("classifications", ["public_regulation"])
        ) - {"public_regulation"}:
            raise ValueError("商用套餐禁止内部资料范围")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if rights.get("categories") and set(rights["categories"]) - {
                row[0] for row in c.execute("SELECT id FROM categories")
            }:
                raise ValueError("套餐包含不存在的分类，请刷新后重新选择")
            c.execute(
                "INSERT OR REPLACE INTO plans VALUES(?,?,?,?,?,?,?)",
                (
                    pid,
                    name,
                    price,
                    days,
                    annual,
                    json.dumps(rights),
                    int(values.get("active", True)),
                ),
            )
        self.audit(u["id"], "plan_save", pid)
        return {"id": pid}

    @staticmethod
    def _renewal_start(c, uid, plan_id, entitlements, now):
        """Validate the current subscription and the order snapshot in one transaction."""
        current = c.execute(
            "SELECT plan_id,expires FROM subscriptions WHERE user_id=?", (uid,)
        ).fetchone()
        if current and current["expires"] > now and current["plan_id"] != plan_id:
            raise ValueError("当前订阅有效期内只能续订原套餐。请到期后再更换套餐，已付款请联系管理员核账。")
        seats = json.loads(entitlements).get("seats", 1)
        members = c.execute(
            """SELECT COUNT(*) FROM users WHERE parent_id=? AND disabled=0
               AND (expires=0 OR expires>?)""",
            (uid, now),
        ).fetchone()[0]
        if members > seats:
            raise ValueError(
                f"仍有 {members} 名有效成员，所选套餐仅有 {seats} 个席位。请先联系管理员调整成员或选择更多席位。"
            )
        return max(now, current["expires"]) if current else now

    def order(self, u, plan_id, period):
        if self.realm != "commercial" or u["role"] != "customer":
            raise Forbidden("仅商用客户可购买订阅")
        if u.get("parent_id"):
            raise Forbidden("成员账号沿用企业订阅，请由主账号购买或续订")
        if period not in {"monthly", "yearly"}:
            raise ValueError("订阅周期无效")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            p = c.execute(
                "SELECT * FROM plans WHERE id=? AND active=1", (plan_id,)
            ).fetchone()
            if not p:
                raise ValueError("套餐不存在")
            amount = p["price_cents"] if period == "monthly" else p["annual_price_cents"]
            if amount <= 0:
                raise ValueError("免费套餐需管理员明确开通，不能伪造支付")
            now = time.time()
            self._renewal_start(c, u["id"], plan_id, p["entitlements"], now)
            oid = secrets.token_hex(16)
            c.execute(
                "INSERT INTO orders(id,user_id,plan_id,period,amount_cents,days,entitlements,status,created,expires) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    oid,
                    u["id"],
                    plan_id,
                    period,
                    amount,
                    p["days"] if period == "monthly" else 365,
                    p["entitlements"],
                    "pending",
                    now,
                    now + 1800,
                ),
            )
        self.audit(u["id"], "order_create", oid)
        return self.get_order(u, oid)

    def expire_orders(self):
        if self.realm != "commercial":
            return
        with self.connect() as c:
            c.execute("UPDATE orders SET status='timed_out' WHERE status='pending' AND expires<=?",
                      (time.time(),))

    def cancel_order(self, u, oid):
        if (self.realm != "commercial" or u["role"] != "customer" or u.get("parent_id")
                or u.get("_scopes") is not None):
            raise Forbidden("仅订阅主账号可以取消自己的付款")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            result = c.execute("""UPDATE orders SET status='voided'
                WHERE id=? AND user_id=? AND status='pending' AND expires>?""",
                (oid, u["id"], time.time()))
            if result.rowcount != 1:
                raise ValueError("仅可取消本人未超时的待支付订单，请刷新订单状态")
        self.audit(u["id"], "order_cancel", oid)
        return {"status": "voided"}

    def get_order(self, u, oid):
        self.expire_orders()
        with self.connect() as c:
            r = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        if not r or (r["user_id"] != u["id"] and u["role"] != "superadmin"):
            raise Forbidden("订单不可访问")
        return dict(r)

    def orders(self, u):
        self.expire_orders()
        now = time.time()
        with self.connect() as c:
            q = (
                "SELECT * FROM orders ORDER BY (status='review') DESC, created DESC LIMIT 200"
                if u["role"] == "superadmin"
                else "SELECT * FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 200"
            )
            return [
                {
                    **dict(r),
                    "payment_deadline_passed": r["status"] == "timed_out",
                    "server_time": now,
                }
                for r in c.execute(q, () if u["role"] == "superadmin" else (u["id"],))
            ]

    def paid_notification(self, gateway, params):
        if self.realm != "commercial":
            raise Forbidden("内部系统禁止支付回调")
        gateway.verify(params)
        if params.get("trade_status") not in {"TRADE_SUCCESS", "TRADE_FINISHED"}:
            return {"accepted": True, "paid": False}
        try:
            amount = Decimal(params["total_amount"]) * 100
            if amount != amount.to_integral_value():
                raise ValueError("金额精度无效")
        except (KeyError, InvalidOperation):
            raise ValueError("支付金额无效")
        oid = params["out_trade_no"]
        trade = params.get("trade_no", "")
        if not trade or len(trade) > 100:
            raise ValueError("支付流水无效")
        return self.settle(oid, trade, int(amount), "alipay")

    def bind_checkout(self, u, oid, channel):
        if (self.realm != "commercial" or u["role"] != "customer" or u.get("parent_id")
                or u.get("_scopes") is not None):
            raise Forbidden("仅订阅主账号可付款")
        with self.connect() as c:
            result = c.execute("""UPDATE orders SET channel=? WHERE id=? AND user_id=?
                AND status='pending' AND expires>? AND (channel='' OR channel=?)""",
                (channel, oid, u["id"], time.time(), channel))
            if not result.rowcount:
                raise ValueError("订单不可支付、已超时或已选择其他渠道，请核对订单")
            order = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
            self._renewal_start(c, u["id"], order["plan_id"], order["entitlements"], time.time())
        return self.get_order(u, oid)

    def report_transfer(self, u, oid, note=""):
        if (self.realm != "commercial" or u["role"] != "customer" or u.get("parent_id")
                or u.get("_scopes") is not None):
            raise Forbidden("仅订阅主账号可提交付款信息")
        if not isinstance(note, str) or len(note.strip()) > 100:
            raise ValueError("付款说明过长")
        with self.connect() as c:
            result = c.execute("""UPDATE orders SET status='review',payment_note=?
                WHERE id=? AND user_id=? AND channel IN ('manual_wechat','manual_alipay')
                AND status='pending' AND expires>?""", (note.strip(), oid, u["id"], time.time()))
            if not result.rowcount:
                raise ValueError("无法提交，请刷新订单。超时已付款请联系管理员核账")
        self.audit(u["id"], "transfer_submit", oid)
        return {"ok": True}

    def review_transfer(self, u, values):
        if self.realm != "commercial" or u["role"] != "superadmin" or u.get("_scopes") is not None:
            raise Forbidden("仅商用主管理员可核账")
        oid = values["id"]
        order = self.get_order(u, oid)
        if order["channel"] not in ("manual_wechat", "manual_alipay"):
            raise Forbidden("仅允许核对人工收款订单")
        if values["decision"] == "reject":
            reason = str(values.get("reason") or "").strip()
            if not 1 <= len(reason) <= 120:
                raise ValueError("请填写退回原因")
            with self.connect() as c:
                if not c.execute("""UPDATE orders SET status='rejected',review_note=?,reviewer=?
                    WHERE id=? AND status='review'""", (reason, u["id"], oid)).rowcount:
                    raise ValueError("订单未在待核账状态")
            self.audit(u["id"], "transfer_reject", oid)
            return {"ok": True}
        trade = values.get("trade_no")
        if (values["decision"] != "approve" or not isinstance(trade, str)
                or not trade.isascii() or not trade.isalnum() or not 8 <= len(trade) <= 64
                or type(values.get("amount_cents")) is not int):
            raise ValueError("请填写到账金额与收款方完整交易流水号")
        return self.settle(oid, trade.upper(), values["amount_cents"], order["channel"], u["id"])

    def settle(self, oid, trade, amount, channel, reviewer=""):
        if self.realm != "commercial":
            raise Forbidden("内部库禁止收款")
        with self.lock, self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
            if not r or amount != r["amount_cents"] or (r["channel"] or "alipay") != channel:
                raise Forbidden("订单、渠道或金额不匹配")
            if r["status"] == "paid":
                if r["trade_no"] != trade:
                    raise Forbidden("重复订单流水冲突")
                return {"accepted": True, "paid": True, "duplicate": True}
            if not reviewer and (r["status"] in ("voided", "timed_out") or r["expires"] <= time.time()):
                raise ValueError("订单已取消或超时，到账需人工核对")
            if r["status"] == "pending" and reviewer and r["expires"] <= time.time():
                raise ValueError("订单已超时，请单独核对账单")
            if r["status"] not in (("pending", "review") if reviewer else ("pending",)):
                raise ValueError("订单状态已变化，请刷新")
            if c.execute("SELECT 1 FROM orders WHERE trade_no=?", (trade,)).fetchone():
                raise ValueError("流水已用于其他订单，请核账")
            # A different order may have activated a plan since checkout.
            now = time.time()
            start = self._renewal_start(
                c, r["user_id"], r["plan_id"], r["entitlements"], now
            )
            expires = start + r["days"] * 86400
            c.execute(
                "UPDATE orders SET status='paid',trade_no=?,paid_at=?,channel=?,reviewer=? WHERE id=?",
                (trade, now, channel, reviewer, oid),
            )
            c.execute(
                "INSERT OR REPLACE INTO subscriptions VALUES(?,?,?,?)",
                (r["user_id"], r["plan_id"], expires, r["entitlements"]),
            )
            # Payment renews billing validity, never clears a security/admin-disabled flag.
            c.execute(
                "UPDATE users SET expires=?,plan=? WHERE id=?",
                (expires, r["plan_id"], r["user_id"]),
            )
        self.audit(reviewer or r["user_id"], "payment_confirmed", oid)
        return {"accepted": True, "paid": True}

    def subscription(self, u):
        with self.connect() as c:
            r = c.execute(
                "SELECT * FROM subscriptions WHERE user_id=?",
                (u["parent_id"] or u["id"],),
            ).fetchone()
        return dict(r) if r else None

    def free_customer(self, u):
        """A lapsed subscription falls back to free use, not a revoked account."""
        if (self.realm != "commercial" or u["role"] != "customer" or u["parent_id"]
                or u["disabled"]):
            return False
        if u["expires"] == PENDING_ACTIVATION:
            return True
        if 0 < u["expires"] <= time.time() and u["plan"]:
            sub = self.subscription(u)
            # A separate expiry set by an administrator still suspends access.
            return bool(sub and sub["expires"] == u["expires"])
        return False

    def workspace_access(self, u):
        if u["disabled"]:
            return False
        if u["expires"] and u["expires"] <= time.time():
            return self.free_customer(u)
        return self.entitlement(u)

    def entitlement(self, u, d=None, operation=None):
        if self.realm != "commercial" or u["role"] != "customer":
            return True
        if u["expires"] and u["expires"] <= time.time():
            return False
        sub = self.subscription(u)
        # Legacy administrator-provisioned unassigned accounts retain explicit expiry.
        if not sub:
            return not bool(u.get("plan")) and (
                not u["expires"] or u["expires"] > time.time()
            )
        if sub["expires"] <= time.time():
            return False
        rights = json.loads(sub["entitlements"])
        if d:
            if d["classification"] not in rights.get(
                "classifications", ["public_regulation"]
            ):
                return False
            if "categories" in rights:
                with self.connect() as c:
                    row = c.execute(
                        "SELECT category_id FROM document_details WHERE document_id=?",
                        (d["id"],),
                    ).fetchone()
                if not row or row[0] not in rights["categories"]:
                    return False
        if operation:
            action, field = {
                "ask": ("qa_retrieve", "daily_questions"),
                "download": ("download", "daily_downloads"),
            }[operation]
            day = int((time.time() + 8 * 3600) // 86400) * 86400 - 8 * 3600
            with self.connect() as c:
                used = c.execute(
                    "SELECT COUNT(*) FROM audit WHERE actor=? AND action=? AND at>=?",
                    (u["id"], action, day),
                ).fetchone()[0]
            if used >= rights.get(field, 0):
                return False
        return True
