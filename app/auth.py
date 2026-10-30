"""访问层：单账号登录 ＋ 身份来源归一（M0）。

这个系统原来是「本机浏览器直接打开 8010」用的，没有登录。一旦前面加了 Cloudflare
Tunnel，8010 就在公网可达了，而 `/api/task/{id}/approve`、`/api/kill` 这类接口
一被调到就是**真的花钱、真的停任务**。所以身份必须在进门时就定下来，不能靠
请求体里那个自报的 `actor`。

身份来源，按优先级从高到低：

1. `Cf-Access-Authenticated-User-Email`：Cloudflare Access 在边缘验证过之后注入
   的请求头，值是登录邮箱。源站只绑 127.0.0.1、只由 cloudflared 连接，所以这个头
   只可能来自隧道，外部直连伪造不了。
2. `X-Bot-Token`：OneBot 适配层自己的凭据。QQ 号白名单在适配层里判，这里只认
   token；token 对了，actor 记 `BOT_ACTOR`（默认与网页同一个账号）。
3. 登录会话 Cookie：没有隧道、在本机浏览器里直接用时走这条。口令用 scrypt 存，
   Cookie 用 HMAC 签名，带过期时间。
4. 本机回环：`request.client.host` 是 127.0.0.1/::1。命令行、容器内脚本、冒烟
   测试、worker 自己调的接口都走这条。它没有身份——actor 沿用请求体里的自称，
   并且只在「本机」这一层可见。

其余情况一律视为未登录：HTML 请求 303 到 `/login`，`/api/*` 返回 401。

为什么不用 JWT：只有一个账号、一台机器，签名 Cookie 就够，少一个库、少一类
「算法混淆」的坑。`SECRET_KEY` 换了所有会话失效，这是可接受的副作用。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass

LOG = logging.getLogger("wat.auth")

COOKIE = "wt_session"
SESSION_TTL = 7 * 24 * 3600
# 这两个头只有经过隧道/本机适配层才会出现；见模块 docstring。
ACCESS_HEADER = "cf-access-authenticated-user-email"
BOT_HEADER = "x-bot-token"

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
PUBLIC_PATHS = {"/health", "/metrics", "/app.css", "/favicon.ico", "/login", "/logout",
                "/api/bot/onebot"}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


# ---------------------------------------------------------------------------- 口令


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """`scrypt$n$r$p$salt$hash`。参数与 digest 都写进字符串，换参数不用改代码。"""
    salt = salt or secrets.token_bytes(16)
    n, r, p = 2**14, 8, 1
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """校验。`stored` 不是 scrypt 串时返回 False，而不是抛异常。"""
    try:
        scheme, n, r, p, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expect = bytes.fromhex(digest_hex)
    except ValueError:
        return False
    got = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n), r=int(r),
                         p=int(p), dklen=len(expect))
    return hmac.compare_digest(got, expect)


def password_configured() -> bool:
    return bool(_env("WEB_PASSWORD_HASH") or _env("WEB_PASSWORD"))


def check_password(password: str) -> bool:
    """优先用 hash；只有 `WEB_PASSWORD` 时退化成明文比对（仅限本机开发）。"""
    stored = _env("WEB_PASSWORD_HASH")
    if stored:
        return verify_password(password, stored)
    plain = _env("WEB_PASSWORD")
    if plain:
        return hmac.compare_digest(password.encode(), plain.encode())
    return False


# ---------------------------------------------------------------------------- 会话


def secret() -> bytes:
    return _env("SECRET_KEY", _env("WEB_PASSWORD") or "insecure-dev-secret").encode()


def _sign(payload: str) -> str:
    return hmac.new(secret(), payload.encode(), hashlib.sha256).hexdigest()


def make_session(user: str) -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps({"u": user, "exp": int(time.time()) + SESSION_TTL}).encode()
    ).decode().rstrip("=")
    return f"{payload}.{_sign(payload)}"


def read_session(token: str | None) -> str | None:
    """过期的、签名不对的、缺字段的，一律当没登录。"""
    if not token or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(_sign(payload), sig):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if int(data.get("exp", 0)) < time.time():
            return None
        user = str(data.get("u") or "")
        return user or None
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------- 身份


@dataclass(frozen=True)
class Identity:
    kind: str   # access / bot / session / local
    name: str   # 写进 decisions 的 actor


def bot_token_ok(token: str | None) -> bool:
    """按字节比：`compare_digest` 对非 ASCII 的 str 会抛 TypeError，而 token 来自请求头。"""
    expected = _env("BOT_TOKEN")
    return bool(expected) and bool(token) and hmac.compare_digest(
        str(token).encode(), expected.encode()
    )


def report_secret() -> str:
    """NapCat→app 上报该用哪把密钥。

    为什么要和 `BOT_TOKEN` 分开（2026-10-30）：同一把密钥活着双职——app 用它校验
    NapCat 上报，我们的脚本又用它调 NapCat 的 HTTP API。轮换任意一头都会打断另一头，
    而 NapCat 换 token 要重启、重启就掉登录态（要重新扫码）。
    现在上报只认 `NAPCAT_REPORT_TOKEN`；没配才退回 `BOT_TOKEN`（老部署不用改）。
    """
    return _env("NAPCAT_REPORT_TOKEN") or _env("BOT_TOKEN")


def report_token_ok(token: str | None) -> bool:
    expected = report_secret()
    return bool(expected) and bool(token) and hmac.compare_digest(
        str(token).encode(), expected.encode()
    )


def signature_ok(secret: str, raw: bytes, header: str | None) -> bool:
    """OneBot 11 的 HTTP 签名：`X-Signature: sha1=<hex(hmac_sha1(body, token))>`。

    NapCat 的 HTTP 上报实测**只发 `X-Self-ID` + `X-Signature`**，不带任何 Bearer
    头（2026-10-25 01:50 UTC 抓到的真实请求）。只认令牌头会永远 401。
    """
    if not secret or not header:
        return False
    want = "sha1=" + hmac.new(secret.encode(), raw or b"", hashlib.sha1).hexdigest()
    return hmac.compare_digest(str(header).strip().lower(), want.lower())

def bot_header_token(headers) -> str | None:
    """从请求头取 bot 令牌。

    NapCat 的「HTTP 上报」只会带 `Authorization: Bearer <token>`；本项目的
    `bot_onebot.HttpApi` 调自己的接口时带 `X-Bot-Token`。两个都认，否则要么
    上报被拒、要么自己人进不来。
    """
    token = headers.get(BOT_HEADER)
    if token:
        return str(token)
    authz = str(headers.get("authorization") or "").strip()
    if authz.lower().startswith("bearer "):
        return authz[7:].strip() or None
    return None
    return None


def _is_local(host: str | None) -> bool:
    """本机判定。注意 IPv6：`::1` 用 split(":") 会得到空串，必须整串先比一次。"""
    host = str(host or "")
    if host in LOCAL_HOSTS:
        return True
    if "." in host:  # 只有 IPv4:port 才需要剥端口
        return host.split(":")[0] in LOCAL_HOSTS
    return False


# -------------------------------------------------------------------------- Access
# 配了 CF_ACCESS_AUD 就验 JWT（边缘签名），没配就只认那个头——后者只是开发态：
# 头和隧道在同一个信任边界里，源站只绑 127.0.0.1，伪造需要先进到宿主。
_jwks: dict[str, object] = {"at": 0.0, "keys": {}}


def _b64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _access_keys(team: str) -> dict:
    """JWKS 缓存一小时。拿不到就抛，让调用方把这次请求当未登录。"""
    import urllib.request

    if _jwks["keys"] and time.time() - float(_jwks["at"]) < 3600:  # type: ignore[arg-type]
        return _jwks["keys"]  # type: ignore[return-value]
    with urllib.request.urlopen(f"https://{team}/cdn-cgi/access/certs", timeout=10) as resp:
        data = json.loads(resp.read())
    keys = {k["kid"]: k for k in data.get("keys", []) if k.get("kid")}
    _jwks.update(at=time.time(), keys=keys)
    return keys


def _access_email(headers) -> str:
    """返回可信邮箱；没有 Access 头时返回空串。"""
    claimed = (headers.get(ACCESS_HEADER) or "").strip()
    if not claimed:
        return ""
    team, aud = _env("CF_ACCESS_TEAM_DOMAIN"), _env("CF_ACCESS_AUD")
    if not (team and aud):
        return claimed
    token = (headers.get("cf-access-jwt-assertion") or "").strip()
    if not token or token.count(".") != 2:
        return ""
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, rsa

        head_s, body_s, sig_s = token.split(".")
        head = json.loads(_b64(head_s))
        key = _access_keys(team).get(head.get("kid"))
        if not key:
            return ""
        n = int.from_bytes(_b64(key["n"]), "big")  # type: ignore[index]
        e = int.from_bytes(_b64(key["e"]), "big")  # type: ignore[index]
        rsa.RSAPublicNumbers(e, n).public_key().verify(
            _b64(sig_s), f"{head_s}.{body_s}".encode(), padding.PKCS1v15(), hashes.SHA256()
        )
        payload = json.loads(_b64(body_s))
    except Exception as exc:  # noqa: BLE001 —— 验签失败、JWKS 拿不到，都按未登录处理
        # 不打印 traceback：畸形 JWT 是**预期内的拒绝路径**，带栈会让人误以为是 bug。
        LOG.warning("Cloudflare Access JWT 校验失败：%s: %s", type(exc).__name__, exc)
        return ""
    audiences = payload.get("aud")
    audiences = audiences if isinstance(audiences, list) else [audiences]
    if aud not in audiences or int(payload.get("exp", 0)) < time.time():
        return ""
    email = str(payload.get("email") or "").strip()
    return email if email.lower() == claimed.lower() else ""


def identify(request) -> Identity | None:
    """按优先级判身份。`request` 只要有 headers / cookies / client.host 就够——测试里
    用假对象也能跑。"""
    headers = getattr(request, "headers", {})
    email = _access_email(headers)
    if email:
        return Identity("access", access_name(email))

    if bot_token_ok(headers.get(BOT_HEADER)):
        return Identity("bot", _env("BOT_ACTOR", _env("WEB_ACTOR", "bot")))

    user = read_session((getattr(request, "cookies", {}) or {}).get(COOKIE))
    if user:
        return Identity("session", _env("WEB_ACTOR", user))

    client = getattr(request, "client", None)
    if _is_local(getattr(client, "host", None)):
        return Identity("local", "local")
    return None


def access_name(raw: str) -> str:
    """把 Access 的邮箱映射成账本里用的短名。

    `ACCESS_ACTOR_MAP="a@b.com=qw,a2@b.com=colleague"`；没配映射时按 `ACCESS_ACTOR`，
    再没有就原样用邮箱。只做「显示名」替换：登录身份仍是 Access 认的那个邮箱，
    所以映射错了也不会多出一个人，只是账本上的名字不好看。
    """
    email = (raw or "").strip().lower()
    mapping = os.environ.get("ACCESS_ACTOR_MAP", "").strip()
    for pair in re.split(r"[;,]", mapping):
        if "=" not in pair:
            continue
        who, name = pair.split("=", 1)
        if who.strip().lower() == email and name.strip():
            return name.strip()
    return _env("ACCESS_ACTOR", raw)


def actor_for(request, claimed: str | None) -> str:
    """把请求体里的自称和认证身份对齐：认证过就以认证为准，只有本机才信自称。"""
    ident = identify(request)
    if ident is None:
        raise PermissionError("未登录")
    if ident.kind == "local":
        return (claimed or "").strip() or "local"
    return ident.name


def public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith("/static/")


__all__ = [
    "ACCESS_HEADER", "BOT_HEADER", "COOKIE", "Identity", "SESSION_TTL", "bot_header_token",
    "actor_for", "bot_token_ok", "check_password", "hash_password", "identify",
    "make_session", "password_configured", "public", "read_session", "verify_password",
]
