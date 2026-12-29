import json
import os
import threading
import time
from django.conf import settings

_firebase_app = None
_firebase_init_attempted = False

_apns_jwt_cache = {"token": None, "issued_at": 0.0}
_apns_jwt_lock = threading.Lock()
_apns_warned_missing = False

APNS_PROD_HOST = "api.push.apple.com"
APNS_SANDBOX_HOST = "api.sandbox.push.apple.com"


def _get_apns_config():
    key_id = os.environ.get("APNS_KEY_ID", "").strip()
    team_id = os.environ.get("APNS_TEAM_ID", "S2FX8YG4PM").strip() or "S2FX8YG4PM"
    bundle_id = os.environ.get("APNS_BUNDLE_ID", "com.tawfiq.realsuccess").strip() or "com.tawfiq.realsuccess"
    voip_topic = os.environ.get("APNS_VOIP_TOPIC", "").strip() or f"{bundle_id}.voip"
    use_sandbox_default = os.environ.get("APNS_USE_SANDBOX", "").strip().lower() in ("true", "1", "yes")
    auth_key_raw = os.environ.get("APNS_AUTH_KEY", "").strip()
    key_path = os.environ.get(
        "APNS_KEY_PATH",
        os.path.join(str(settings.BASE_DIR), "apns-auth-key.p8"),
    ).strip()

    private_key = ""
    if auth_key_raw:
        private_key = auth_key_raw.replace("\\n", "\n")
    elif key_path and os.path.exists(key_path):
        try:
            with open(key_path, "r", encoding="utf-8") as f:
                private_key = f.read()
        except Exception as exc:
            print(f"⚠️ [APNs VoIP] Failed reading key file {key_path}: {exc}", flush=True)

    return {
        "key_id": key_id,
        "team_id": team_id,
        "bundle_id": bundle_id,
        "voip_topic": voip_topic,
        "use_sandbox_default": use_sandbox_default,
        "private_key": private_key,
    }


def is_apns_voip_configured() -> bool:
    cfg = _get_apns_config()
    return bool(cfg["key_id"] and cfg["team_id"] and cfg["private_key"])


def _get_apns_jwt(cfg: dict) -> str:
    now = time.time()
    with _apns_jwt_lock:
        if _apns_jwt_cache["token"] and (now - _apns_jwt_cache["issued_at"]) < 3000:
            return _apns_jwt_cache["token"]
        import jwt

        token = jwt.encode(
            {"iss": cfg["team_id"], "iat": int(now)},
            cfg["private_key"],
            algorithm="ES256",
            headers={"alg": "ES256", "kid": cfg["key_id"]},
        )
        _apns_jwt_cache["token"] = token
        _apns_jwt_cache["issued_at"] = now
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
    if not (cfg["key_id"] and cfg["team_id"] and cfg["private_key"]):
        if not _apns_warned_missing:
            _apns_warned_missing = True
            print(
                "ℹ️ [APNs VoIP] Not configured yet (set APNS_KEY_ID and APNS_KEY_PATH or APNS_AUTH_KEY); "
                "falling back to FCM push.",
                flush=True,
            )
        return

    try:
        from apps.accounts.models import UserProfile

        jwt_token = _get_apns_jwt(cfg)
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

        headers = {
            "authorization": f"bearer {jwt_token}",
            "apns-topic": cfg["voip_topic"],
            "apns-push-type": "voip",
            "apns-priority": "10",
            "apns-expiration": str(int(time.time()) + 45),
        }

        for profile_id, voip_token, voip_env in targets:
            preferred_env = (voip_env or "").strip().lower()
            if preferred_env == "sandbox":
                primary_host, fallback_host = APNS_SANDBOX_HOST, APNS_PROD_HOST
                primary_env, fallback_env = "sandbox", "production"
            elif preferred_env == "production":
                primary_host, fallback_host = APNS_PROD_HOST, APNS_SANDBOX_HOST
                primary_env, fallback_env = "production", "sandbox"
            elif cfg["use_sandbox_default"]:
                primary_host, fallback_host = APNS_SANDBOX_HOST, APNS_PROD_HOST
                primary_env, fallback_env = "sandbox", "production"
            else:
                primary_host, fallback_host = APNS_PROD_HOST, APNS_SANDBOX_HOST
                primary_env, fallback_env = "production", "sandbox"

            try:
                resp = _post_apns_voip(primary_host, voip_token, payload, headers)
                if resp.status_code == 200:
                    apns_id = resp.headers.get("apns-id", "")
                    print(
                        f"✅ [APNs VoIP Sent] host={primary_host} topic={cfg['voip_topic']} id={apns_id}",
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

                # Automatically retry opposite APNs environment on BadDeviceToken
                # (covers Xcode debug vs TestFlight/App Store token mismatch).
                if resp.status_code == 400 and reason == "BadDeviceToken":
                    retry_resp = _post_apns_voip(fallback_host, voip_token, payload, headers)
                    if retry_resp.status_code == 200:
                        apns_id = retry_resp.headers.get("apns-id", "")
                        print(
                            f"✅ [APNs VoIP Sent (fallback)] host={fallback_host} "
                            f"topic={cfg['voip_topic']} id={apns_id}",
                            flush=True,
                        )
                        UserProfile.objects.filter(pk=profile_id).update(voip_env=fallback_env)
                        continue
                    print(
                        f"⚠️ [APNs VoIP Warning] primary={resp.status_code}:{reason} "
                        f"fallback({fallback_host})={retry_resp.status_code}:{retry_resp.text[:200]}",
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
                    f"⚠️ [APNs VoIP Warning] host={primary_host} status={resp.status_code} "
                    f"reason={reason or resp.text[:200]}",
                    flush=True,
                )
            except Exception as send_err:
                print(f"⚠️ [APNs VoIP Send Error] host={primary_host} err={send_err}", flush=True)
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
