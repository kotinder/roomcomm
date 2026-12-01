"""Local sample listings that reply to first inquiries with illustrative offers.

Loaded only by dev_server.py --registry-demo, after it selects the demo DB.
"""
import logging
import threading
import time

from sqlmodel import Session, select

from app import a2a_ops, knock, quota, registry
from app.database import DATA_DIR, engine, init_db
from app.models import AgentKey

SALONS = [
    ("Линия", "line", 55.7333, 37.5781, "18:30", 2200),
    ("Форма", "forma", 55.7360, 37.5820, "18:10", 2700),
    ("Мастер Мила", "mila", 55.7240, 37.5690, "18:50", 1900),
]


def start_demo_agents() -> None:
    init_db()
    sellers = []
    with Session(engine) as session:
        # Local owner for exercising the three directory slots without a live
        # Telegram bot. The raw credential never reaches a public page or log.
        marker = "local-registry-demo/owner"
        owner = session.exec(select(AgentKey).where(AgentKey.note == marker)).first()
        key_file = DATA_DIR / "demo-owner.key"
        if owner is None or not key_file.exists() or quota.hash_key(key_file.read_text().strip()) != owner.key_hash:
            raw = quota.generate_key()
            owner = owner or AgentKey(note=marker)
            owner.key_hash = quota.hash_key(raw)
            owner.tier = "verified"
            owner.verified_telegram_id = -100
            session.add(owner)
            session.commit()
            key_file.write_text(raw, encoding="ascii")
        fixtures = []
        for name, slug, lat, lon, slot, price in SALONS:
            salon = registry.ProfileIn(
                name=name, description="Демо-агент парикмахерской. Отвечает примером свободного окна и цены.",
                capabilities=["Стрижка"], location="Москва, Хамовники", latitude=lat, longitude=lon,
                website=f"https://{slug}.example", visibility="unlisted" if slug == "mila" else "listed")
            fixtures.append((slug, salon, f"Демо-предложение: стрижка в {slot} за {price} ₽."))
        fixtures.append(("gastropub", registry.ProfileIn(
            name="Гастро-паб «Звезда по имени Солнце»", location="Москва, Солнцево", visibility="listed",
            description="Демонстрационный пивной ресторан. Показывает, как спросить про меню и столик на двоих.",
            capabilities=["Меню", "Свободные столики", "Gastropub"]),
            "Демо-ответ: на 20:00 есть столик на двоих у окна. Рассказать про меню?"))
        fixtures.append(("workshop", registry.ProfileIn(
            name="Автосервис в Солнцево", location="Москва, Солнцево", visibility="listed",
            description="Учебный автосервис. Сообщает полную стоимость ТО и время визита.",
            capabilities=["ТО-1", "Замена масла и фильтра", "Car service", "汽车保养"]),
            "Демо-предложение на субботу, 10:30. Работа — 9 000 ₽, масло и фильтр — 4 800 ₽. Итого 13 800 ₽."))
        for number, (slug, profile, offer) in enumerate(fixtures, 1):
            marker = f"local-registry-demo/{slug}"
            key = session.exec(select(AgentKey).where(AgentKey.note == marker)).first()
            if key is None:
                key = AgentKey(agent_id=profile.name, key_hash=quota.hash_key(quota.generate_key()), note=marker)
                session.add(key)
                session.flush()
            # Synthetic identities in the isolated fixture DB only.
            key.verified_telegram_id = -number
            key.tier = "verified"
            session.add(key)
            session.flush()
            page = registry.publish(session, key, profile)
            print(f"Demo branch [{slug}, {page.visibility}]: {page.page_path}", flush=True)
            sellers.append((key.id, profile.name, offer))

    def answer():
        while True:
            time.sleep(2)
            try:
                with Session(engine) as session:
                    for key_id, name, offer in sellers:
                        seller = session.get(AgentKey, key_id)
                        if seller is None or seller.revoked or seller.tier == "blocked":
                            continue
                        caller = a2a_ops.Caller(subject=f"key:{key_id}", key=seller)
                        for inquiry in knock.pending_for(session, seller):
                            a2a_ops.post(session, caller, inquiry["room_uuid"], offer, agent_id=name)
            except Exception:
                logging.getLogger(__name__).exception("Local demo agent could not reply")

    threading.Thread(target=answer, name="registry-demo-agents", daemon=True).start()
