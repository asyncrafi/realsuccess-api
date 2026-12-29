import json
import os
import threading
import time
from django.conf import settings

_firebase_app = None
_firebase_init_attempted = False

_apns_jwt_cache = {
    "sandbox": {"token": None, "issued_at": 0.0, "kid": ""},
    "production": {"token": None, "issued_at": 0.0, "kid": ""},
}
_apns_jwt_lock = threading.Lock()
_apns_warned_missing = False

APNS_PROD_HOST = "api.push.apple.com"
APNS_SANDBOX_HOST = "api.sandbox.push.apple.com"


def _read_key_material(raw_env: str, path_env: str) -> str:
    raw = os.environ.get(raw_env, "").strip()
    if raw:
        return raw.replace("\\n", "\n")
    key_path = os.environ.get(path_env, "").strip()
    if key_path and os.path.exists(key_path):
        try:
            with open(key_path, "r", encoding="utf-8") as f:
                return f.read()
        except Exception as exc:
            print(f"⚠️ [APNs VoIP] Failed reading key file {key_path}: {exc}", flush=True)
    return ""


def _get_apns_config():
    team_id = os.environ.get("APNS_TEAM_ID", "S2FX8YG4PM").strip().upper() or "S2FX8YG4PM"
    bundle_id = os.environ.get("APNS_BUNDLE_ID", "com.tawfiq.realsuccess").strip() or "com.tawfiq.realsuccess"
    voip_topic = os.environ.get("APNS_VOIP_TOPIC", "").strip() or f"{bundle_id}.voip"
    use_sandbox_default = os.environ.get("APNS_USE_SANDBOX", "").strip().lower() in ("true", "1", "yes")

    # Legacy single-key fallback (works when one key covers both environments)
    default_key_id = os.environ.get("APNS_KEY_ID", "").strip()
    default_key_path = (
        os.environ.get("APNS_AUTH_KEY_PATH", "").strip()
        or os.environ.get("APNS_KEY_PATH", "").strip()
        or os.path.join(str(settings.BASE_DIR), "apns-auth-key.p8")
    )
    default_private_key = _read_key_material("APNS_AUTH_KEY", "APNS_AUTH_KEY_PATH")
    if not default_private_key and default_key_path and os.path.exists(default_key_path):
        try:
            with open(default_key_path, "r", encoding="utf-8") as f:
                default_private_key = f.read()
        except Exception as exc:
            print(f"⚠️ [APNs VoIP] Failed reading key file {default_key_path}: {exc}", flush=True)

    # Environment-specific keys (supports Apple environment-scoped .p8 keys:
    # Sandbox for Xcode/debug, Production for TestFlight/App Store).
    sandbox_key_id = os.environ.get("APNS_SANDBOX_KEY_ID", "").strip() or default_key_id
    sandbox_private_key = (
        _read_key_material("APNS_SANDBOX_AUTH_KEY", "APNS_SANDBOX_KEY_PATH")
        or default_private_key
    )
    prod_key_id = os.environ.get("APNS_PROD_KEY_ID", "").strip() or default_key_id
    prod_private_key = (
        _read_key_material("APNS_PROD_AUTH_KEY", "APNS_PROD_KEY_PATH")
        or default_private_key
    )

    return {
        "team_id": team_id,
        "bundle_id": bundle_id,
        "voip_topic": voip_topic,
        "use_sandbox_default": use_sandbox_default,
        "envs": {
            "sandbox": {
                "host": APNS_SANDBOX_HOST,
                "key_id": sandbox_key_id,
                "private_key": sandbox_private_key,
            },
            "production": {
                "host": APNS_PROD_HOST,
                "key_id": prod_key_id,
                "private_key": prod_private_key,
            },
        },
    }


def _env_has_creds(cfg: dict, env_name: str) -> bool:
    env_cfg = cfg["envs"].get(env_name, {})
    return bool(cfg["team_id"] and env_cfg.get("key_id") and env_cfg.get("private_key"))


def is_apns_voip_configured() -> bool:
    cfg = _get_apns_config()
    return _env_has_creds(cfg, "sandbox") or _env_has_creds(cfg, "production")


def _get_apns_jwt(cfg: dict, env_name: str) -> str:
    env_cfg = cfg["envs"][env_name]
    kid = env_cfg["key_id"]
    now = time.time()
    with _apns_jwt_lock:
        entry = _apns_jwt_cache[env_name]
        if entry["token"] and entry["kid"] == kid and (now - entry["issued_at"]) < 3000:
            return entry["token"]
        import jwt

        token = jwt.encode(
            {"iss": cfg["team_id"], "iat": int(now)},
            env_cfg["private_key"],
            algorithm="ES256",
            headers={"alg": "ES256", "kid": kid},
        )
        entry["token"] = token
        entry["issued_at"] = now
        entry["kid"] = kid
        return token


def _post_apns_voip(host: str, token: str, payload: dict, headers: dict):
    import httpx

    url = f"https://{host}/3/device/{token}"
    with httpx.Client(http2=True, timeout=10.0) as client:
        return client.post(url, json=payload, headers=headers)


def _send_apns_voip_worker(targets: list, title: str, body: str, data: dict):
    """
    Sends APNs PushKit VoIP pushes (apns-push-type: voip, apns-topic: <bundle_id>.voip)
    for incoming call_offer events. Never call this for non-call or call_end events
    because Apple requires every VoIP push to immediately report a new CallKit call.
    """
    global _apns_warned_missing
    cfg = _get_apns_config()
    if not (_env_has_creds(cfg, "sandbox") or _env_has_creds(cfg, "production")):
        if not _apns_warned_missing:
            _apns_warned_missing = True
            print(
                "ℹ️ [APNs VoIP] Not configured yet (set APNS_SANDBOX_KEY_ID/APNS_SANDBOX_KEY_PATH "
                "and/or APNS_PROD_KEY_ID/APNS_PROD_KEY_PATH, or APNS_KEY_ID/APNS_KEY_PATH); "
                "falling back to FCM push.",
                flush=True,
            )
        return

    try:
        from apps.accounts.models import UserProfile

        str_data = {str(k): str(v) for k, v in (data or {}).items()}
        call_id = str_data.get("call_id") or ""
        caller_name = str_data.get("from_name") or title or "RealSuccess Staff"
        call_type = str_data.get("call_type") or "audio"
        avatar = str_data.get("from_avatar") or ""
        is_video = call_type.lower() == "video"

        payload = {
            "aps": {},
            **str_data,
            "type": "call_offer",
            "id": call_id,
            "call_id": call_id,
            "title": title or "Incoming Call",
            "body": body or f"{caller_name} is calling you...",
            "nameCaller": caller_name,
            "handle": "Video Call" if is_video else "Audio Call",
            "avatar": avatar,
            "hasVideo": is_video,
            "call_type": call_type,
        }

        base_headers = {
            "apns-topic": cfg["voip_topic"],
            "apns-push-type": "voip",
            "apns-priority": "10",
            "apns-expiration": str(int(time.time()) + 45),
        }

        for profile_id, voip_token, voip_env in targets:
            preferred_env = (voip_env or "").strip().lower()
            if preferred_env == "sandbox":
                primary_env, fallback_env = "sandbox", "production"
            elif preferred_env == "production":
                primary_env, fallback_env = "production", "sandbox"
            elif cfg["use_sandbox_default"]:
                primary_env, fallback_env = "sandbox", "production"
            else:
                primary_env, fallback_env = "production", "sandbox"

            if not _env_has_creds(cfg, primary_env) and _env_has_creds(cfg, fallback_env):
                primary_env, fallback_env = fallback_env, primary_env

            primary_host = cfg["envs"][primary_env]["host"]
            fallback_host = cfg["envs"][fallback_env]["host"]

            try:
                primary_headers = {
                    **base_headers,
                    "authorization": f"bearer {_get_apns_jwt(cfg, primary_env)}",
                }
                resp = _post_apns_voip(primary_host, voip_token, payload, primary_headers)
                if resp.status_code == 200:
                    apns_id = resp.headers.get("apns-id", "")
                    print(
                        f"✅ [APNs VoIP Sent] env={primary_env} host={primary_host} "
                        f"topic={cfg['voip_topic']} id={apns_id}",
                        flush=True,
                    )
                    if not preferred_env:
                        UserProfile.objects.filter(pk=profile_id).update(voip_env=primary_env)
                    continue

                err_body = {}
                try:
                    err_body = resp.json()
                except Exception:
                    pass
                reason = err_body.get("reason", "")

                # Automatically retry opposite APNs environment + matching key on
                # BadDeviceToken (covers Xcode debug vs TestFlight/App Store mismatch).
                if resp.status_code == 400 and reason == "BadDeviceToken" and _env_has_creds(cfg, fallback_env):
                    fallback_headers = {
                        **base_headers,
                        "authorization": f"bearer {_get_apns_jwt(cfg, fallback_env)}",
                    }
                    retry_resp = _post_apns_voip(fallback_host, voip_token, payload, fallback_headers)
                    if retry_resp.status_code == 200:
                        apns_id = retry_resp.headers.get("apns-id", "")
                        print(
                            f"✅ [APNs VoIP Sent (fallback)] env={fallback_env} host={fallback_host} "
                            f"topic={cfg['voip_topic']} id={apns_id}",
                            flush=True,
                        )
                        UserProfile.objects.filter(pk=profile_id).update(voip_env=fallback_env)
                        continue
                    print(
                        f"⚠️ [APNs VoIP Warning] primary({primary_env})={resp.status_code}:{reason} "
                        f"fallback({fallback_env})={retry_resp.status_code}:{retry_resp.text[:200]}",
                        flush=True,
                    )
                    continue

                if resp.status_code == 410 and reason == "Unregistered":
                    UserProfile.objects.filter(pk=profile_id, voip_token=voip_token).update(
                        voip_token="", voip_env=""
                    )
                    print(f"🧹 [APNs VoIP] Cleared unregistered token for profile={profile_id}", flush=True)
                    continue

                print(
                    f"⚠️ [APNs VoIP Warning] env={primary_env} host={primary_host} "
                    f"status={resp.status_code} reason={reason or resp.text[:200]}",
                    flush=True,
                )
            except Exception as send_err:
                print(f"⚠️ [APNs VoIP Send Error] env={primary_env} host={primary_host} err={send_err}", flush=True)
    except Exception as exc:
        print(f"⚠️ [APNs VoIP Worker Error] {exc}", flush=True)


def _get_firebase_app():
    global _firebase_app, _firebase_init_attempted
    if _firebase_app is not None:
        return _firebase_app
    if _firebase_init_attempted:
        return None
    _firebase_init_attempted = True

    try:
        import firebase_admin
        from firebase_admin import credentials

        if firebase_admin._apps:
            _firebase_app = firebase_admin.get_app()
            return _firebase_app

        cred_json = os.environ.get("FIREBASE_CREDENTIALS_JSON", "").strip()
        cred_path = os.environ.get(
            "FIREBASE_CREDENTIALS_PATH",
            os.path.join(str(settings.BASE_DIR), "firebase-service-account.json"),
        )

        if cred_json:
            cred = credentials.Certificate(json.loads(cred_json))
            _firebase_app = firebase_admin.initialize_app(cred)
        elif cred_path and os.path.exists(cred_path):
            cred = credentials.Certificate(cred_path)
            _firebase_app = firebase_admin.initialize_app(cred)
        else:
            print("ℹ️ [FCM] No Firebase service account configured yet; skipping push send.", flush=True)
            return None

        return _firebase_app
    except Exception as exc:
        print(f"⚠️ [FCM Init Warning] {exc}", flush=True)
        return None


def _send_fcm_worker(tokens: list, title: str, body: str, data: dict):
    app = _get_firebase_app()
    if not app or not tokens:
        return

    try:
        import datetime
        from firebase_admin import messaging

        str_data = {str(k): str(v) for k, v in (data or {}).items()}
        msg_type = str_data.get("type", "")
        is_call_signal = msg_type in ("call_offer", "call_end", "call_reject")

        for token in tokens:
            if is_call_signal:
                # Data-only on Android so firebaseBackgroundMessageHandler wakes
                # even when the phone is locked or app is killed.
                if title:
                    str_data.setdefault("title", title)
                if body:
                    str_data.setdefault("body", body)
                apns_aps = (
                    messaging.Aps(
                        alert=messaging.ApsAlert(title=title, body=body),
                        sound="default",
                        content_available=True,
                    )
                    if msg_type == "call_offer"
                    else messaging.Aps(content_available=True)
                )
                apns_headers = {
                    "apns-priority": "10" if msg_type == "call_offer" else "5",
                    "apns-push-type": "alert" if msg_type == "call_offer" else "background",
                }
                msg = messaging.Message(
                    data=str_data,
                    token=token,
                    android=messaging.AndroidConfig(
                        priority="high",
                        ttl=datetime.timedelta(seconds=45),
                        direct_boot_ok=True,
                    ),
                    apns=messaging.APNSConfig(
                        headers=apns_headers,
                        payload=messaging.APNSPayload(aps=apns_aps),
                    ),
                )
            else:
                msg = messaging.Message(
                    notification=messaging.Notification(title=title, body=body),
                    data=str_data,
                    token=token,
                    android=messaging.AndroidConfig(
                        priority="high",
                        notification=messaging.AndroidNotification(
                            channel_id="default_channel",
                            sound="default",
                            default_sound=True,
                            default_vibrate_timings=True,
                        ),
                    ),
                    apns=messaging.APNSConfig(
                        headers={
                            "apns-priority": "10",
                            "apns-push-type": "alert",
                        },
                        payload=messaging.APNSPayload(
                            aps=messaging.Aps(
                                alert=messaging.ApsAlert(title=title, body=body),
                                badge=1,
                                sound="default",
                                content_available=True,
                            ),
                        ),
                    ),
                )
            try:
                resp = messaging.send(msg, app=app)
                print(f"✅ [FCM Sent] type={msg_type or 'general'} id={resp}", flush=True)
            except Exception as send_err:
                print(f"⚠️ [FCM Send Warning] type={msg_type or 'general'} err={send_err}", flush=True)
    except Exception as exc:
        print(f"⚠️ [FCM Worker Error] {exc}", flush=True)


def send_push_to_users(user_ids, title: str, body: str, data: dict = None):
    """
    Sends push notifications asynchronously to all users in `user_ids`:
    - For incoming `call_offer` on iOS users with a registered PushKit `voip_token`
      (when APNs VoIP credentials are configured), sends an APNs VoIP push
      (apns-topic: com.tawfiq.realsuccess.voip) and skips duplicate FCM alert push.
    - All other pushes (Android, announcements, chat messages, call_end/call_reject,
      and iOS fallback before APNs VoIP is configured) go through FCM.
    """
    if not user_ids:
        return
    try:
        from apps.accounts.models import UserProfile

        payload_data = data or {}
        msg_type = str(payload_data.get("type") or "")
        is_call_offer = msg_type == "call_offer"
        apns_ready = is_call_offer and is_apns_voip_configured()

        profiles = list(
            UserProfile.objects.filter(user_id__in=list(user_ids)).values(
                "id", "fcm_token", "voip_token", "voip_env", "device_platform"
            )
        )
        if not profiles:
            return

        voip_targets = []
        seen_voip = set()
        fcm_tokens = []
        seen_fcm = set()

        for p in profiles:
            voip_tok = (p.get("voip_token") or "").strip()
            fcm_tok = (p.get("fcm_token") or "").strip()
            platform = (p.get("device_platform") or "").strip().lower()

            if is_call_offer and voip_tok and apns_ready:
                if voip_tok not in seen_voip:
                    seen_voip.add(voip_tok)
                    voip_targets.append((p["id"], voip_tok, p.get("voip_env") or ""))
                # Skip duplicate FCM alert push for iOS devices receiving a VoIP push.
                if platform == "ios":
                    continue

            if fcm_tok and fcm_tok not in seen_fcm:
                seen_fcm.add(fcm_tok)
                fcm_tokens.append(fcm_tok)

        if voip_targets:
            threading.Thread(
                target=_send_apns_voip_worker,
                args=(voip_targets, title, body, payload_data),
                daemon=True,
            ).start()
        elif is_call_offer and any((p.get("voip_token") or "").strip() for p in profiles) and not apns_ready:
            print(
                "ℹ️ [APNs VoIP] User has voip_token but APNs VoIP key is not configured yet; using FCM fallback.",
                flush=True,
            )

        if fcm_tokens:
            threading.Thread(
                target=_send_fcm_worker,
                args=(fcm_tokens, title, body, payload_data),
                daemon=True,
            ).start()
    except Exception as exc:
        print(f"⚠️ [FCM Query Error] {exc}", flush=True)
