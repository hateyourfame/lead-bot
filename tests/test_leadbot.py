import pytest
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import select
from app import main
from app.core import phone
from app.db import Lead, make_db, init_db

@pytest.mark.parametrize('value', ['123', 'abc', '+7 999 123 45 67 x', None])
def test_invalid_phone(value):
    with pytest.raises(ValueError): phone(value)

def test_valid_phone():
    assert phone('+7 (999) 123-45-67') == '+7 (999) 123-45-67'

@pytest.mark.asyncio
async def test_storage_and_ownership(tmp_path):
    engine, sessions = make_db(f'sqlite+aiosqlite:///{tmp_path}/test.db')
    await init_db(engine, sessions)
    async with sessions() as s:
        s.add_all([Lead(user_id=101, service='A', name='A', phone='1234567', consent_text='yes'), Lead(user_id=202, service='B', name='B', phone='1234567', consent_text='yes')]); await s.commit()
    async with sessions() as s:
        items=(await s.scalars(select(Lead).where(Lead.user_id==101))).all()
        assert len(items)==1 and items[0].name=='A'
    await engine.dispose()

@pytest.mark.asyncio
async def test_api_security_and_creation(tmp_path, monkeypatch):
    engine, sessions = make_db(f'sqlite+aiosqlite:///{tmp_path}/api.db')
    await init_db(engine,sessions)
    monkeypatch.setattr(main,'sessions',sessions)
    monkeypatch.setattr(main.config,'SECRET','secret-test-key')
    monkeypatch.setattr(main.config,'CONSENT','Согласие')
    notified=[]
    async def notify(bot,lead): notified.append(lead.id)
    monkeypatch.setattr(main,'notify',notify)
    app=main.web.Application(); app['bot']=object(); app.router.add_post('/api/leads',main.api_lead)
    client=TestClient(TestServer(app)); await client.start_server()
    data={'name':'Тест','phone':'+79991234567','service':'Мойка','consent':True}
    try:
        assert (await client.post('/api/leads',json=data)).status==401
        assert (await client.post('/api/leads',json={**data,'consent':False},headers={'X-API-Key':'secret-test-key'})).status==400
        response=await client.post('/api/leads',json=data,headers={'X-API-Key':'secret-test-key'})
        assert response.status==201
        result=await response.json(); assert notified==[result['id']]
        async with sessions() as s:
            lead=await s.get(Lead,result['id']); assert lead.source=='website' and lead.user_id is None
    finally:
        await client.close(); await engine.dispose()

@pytest.mark.asyncio
async def test_client_sees_only_own_leads(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    engine, sessions = make_db(f'sqlite+aiosqlite:///{tmp_path}/mine.db')
    await init_db(engine, sessions)
    async with sessions() as s:
        s.add_all([Lead(user_id=101,service='Своя',name='A',phone='1234567',consent_text='yes'),Lead(user_id=202,service='Чужая',name='B',phone='1234567',consent_text='yes')]); await s.commit()
    monkeypatch.setattr(main,'sessions',sessions)
    message=SimpleNamespace(answer=AsyncMock())
    callback=SimpleNamespace(from_user=SimpleNamespace(id=101),message=message,answer=AsyncMock())
    await main.mine(callback)
    text=message.answer.await_args.args[0]
    assert 'Своя' in text and 'Чужая' not in text
    await engine.dispose()

@pytest.mark.asyncio
async def test_manager_screen_rejects_client(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    engine, sessions = make_db(f'sqlite+aiosqlite:///{tmp_path}/roles.db')
    await init_db(engine, sessions)
    monkeypatch.setattr(main,'sessions',sessions)
    monkeypatch.setattr(main.config,'ADMINS',set())
    callback=SimpleNamespace(from_user=SimpleNamespace(id=101),data='list:0',message=SimpleNamespace(answer=AsyncMock()),answer=AsyncMock())
    await main.listing(callback)
    callback.message.answer.assert_not_awaited()
    assert callback.answer.await_args.kwargs['show_alert'] is True
    await engine.dispose()
