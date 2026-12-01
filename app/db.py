from datetime import datetime, timezone
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncAttrs, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(AsyncAttrs, DeclarativeBase):
    pass

class Service(Base):
    __tablename__ = 'services'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    question: Mapped[str] = mapped_column(String(300), default='Опишите, что вам нужно')
    active: Mapped[bool] = mapped_column(Boolean, default=True)

class Manager(Base):
    __tablename__ = 'managers'
    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

class Setting(Base):
    __tablename__ = 'settings'
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text)

class Lead(Base):
    __tablename__ = 'leads'
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, index=True, nullable=True)
    service: Mapped[str] = mapped_column(String(100))
    answer: Mapped[str] = mapped_column(Text, default='')
    name: Mapped[str] = mapped_column(String(100))
    phone: Mapped[str] = mapped_column(String(30))
    comment: Mapped[str] = mapped_column(Text, default='')
    photo: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default='Новая')
    manager_comment: Mapped[str] = mapped_column(Text, default='')
    assignee: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source: Mapped[str] = mapped_column(String(30), default='telegram')
    consent_text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

def make_db(url):
    engine = create_async_engine(url, pool_pre_ping=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)

async def init_db(engine, sessions):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with sessions() as s:
        if not (await s.scalars(select(Service.id))).first():
            s.add_all([Service(name='Детейлинг', question='Какие работы нужны и какой у вас автомобиль?'), Service(name='Ремонт', question='Что необходимо отремонтировать?'), Service(name='Консультация', question='Какой вопрос вы хотите обсудить?')])
            await s.commit()
