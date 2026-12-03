"""Registro in memoria per i test: come tenants.Registry, senza database."""
from condominio.impostazioni import SISTEMA, UTENTE
from condominio.tenants import Registry, Tenant, items, phones


def tenant(user_id=1, username=None, phone_number_id="", attivo=True, **values) -> Tenant:
    values = {k.replace("email_", "email."): str(v) for k, v in values.items()}
    return Tenant(user_id, username or f"amm{user_id}", f"Amministratore {user_id}", attivo,
                  UTENTE.load(values), phone_number_id)


def registry(*tenants, legacy_owner=None, **system) -> Registry:
    r = Registry()
    r.system = SISTEMA.load({k: str(v) for k, v in system.items()})
    r.legacy_owner = legacy_owner
    r.tenants = {t.id: t for t in tenants}
    for t in tenants:  # come gestione.numeri
        if t.flag("WHATSAPP_ENABLED") and not t.phone_number_id:
            r.numbers.update({("whatsapp", n): t.id for n in phones(t.get("WHATSAPP_ALLOWED_SENDERS"))})
        if t.flag("TELEGRAM_ENABLED") and not t.get("BOT_API_KEY"):
            r.numbers.update({("telegram", n): t.id for k in ("ALLOWED_USER_IDS", "ALLOWED_CHAT_IDS")
                              for n in items(t.get(k))})
    return r
