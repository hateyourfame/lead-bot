import asyncio
import html
import logging
import secrets
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode, ChatType
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from sqlalchemy import select, func
from . import config
from .core import clean, phone
from .db import Lead, Manager, Service, Setting, make_db, init_db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)
engine, sessions = make_db(config.DB_URL)
r = Router()
E = html.escape
STATUSES = ('Новая', 'В работе', 'Выполнена', 'Отменена')

def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=c) for t, c in row] for row in rows])

def menu(manager=False, admin=False):
    rows = [[('Новая заявка', 'new'), ('Мои заявки', 'mine')]]
    if manager or admin: rows.append([('Заявки', 'list:0'), ('Статистика', 'stats')])
    if admin: rows.append([('Управление', 'admin')])
    return kb(rows)

async def role(uid):
    if uid in config.ADMINS: return 'admin'
    async with sessions() as s:
        return 'manager' if await s.get(Manager, uid) else 'client'

async def require_manager(uid):
    return await role(uid) in ('admin', 'manager')

def detail(l):
    return (f'<b>Заявка №{l.id}</b> • {E(l.status)}\nУслуга: {E(l.service)}\n'
            f'Запрос: {E(l.answer)}\nИмя: {E(l.name)}\nТелефон: {E(l.phone)}\n'
            f'Комментарий: {E(l.comment or "—")}\nИсточник: {E(l.source)}\n'
            f'Ответственный: {l.assignee or "не назначен"}\nКомментарий менеджера: {E(l.manager_comment or "—")}')

def lead_kb(i):
    return kb([[('В работу', f'st:{i}:1'), ('Выполнена', f'st:{i}:2')], [('Отменена', f'st:{i}:3'), ('Новая', f'st:{i}:0')], [('Назначить', f'assign:{i}'), ('Комментарий', f'comment:{i}')], [('К списку', 'list:0')]])

async def notify(bot, lead):
    async with sessions() as s:
        ids = set((await s.scalars(select(Manager.telegram_id))).all()) | config.ADMINS
    for uid in ids:
        try:
            await bot.send_message(uid, detail(lead), reply_markup=lead_kb(lead.id))
            if lead.photo: await bot.send_photo(uid, lead.photo, caption=f'Фото к заявке №{lead.id}')
        except Exception:
            log.warning('Не удалось уведомить менеджера %s', uid)

class Form(StatesGroup):
    consent = State(); service = State(); answer = State(); name = State(); phone = State(); comment = State(); photo = State(); confirm = State()
class Manage(StatesGroup):
    search = State(); comment = State(); service_add = State(); question = State(); manager_add = State(); manager_remove = State(); greeting = State()

async def main_menu(message, uid):
    async with sessions() as s:
        greeting = await s.get(Setting, 'greeting')
    user_role = await role(uid)
    await message.answer(E(greeting.value if greeting else 'Здравствуйте! Поможем оформить заявку.'), reply_markup=menu(user_role == 'manager', user_role == 'admin'))

@r.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await main_menu(message, message.from_user.id)

@r.message(Command('cancel'))
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer('Действие отменено.', reply_markup=ReplyKeyboardRemove())
    await main_menu(message, message.from_user.id)

@r.callback_query(F.data == 'new')
async def new(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await state.set_state(Form.consent)
    await c.message.answer(E(config.CONSENT), reply_markup=kb([[('Согласен(на)', 'consent:yes'), ('Отказаться', 'consent:no')]]))
    await c.answer()

@r.callback_query(Form.consent, F.data.startswith('consent:'))
async def consent(c: CallbackQuery, state: FSMContext):
    if c.data == 'consent:no':
        await state.clear(); await c.message.answer('Без согласия заявка не создаётся.'); await c.answer(); return
    async with sessions() as s: services = (await s.scalars(select(Service).where(Service.active.is_(True)).order_by(Service.id))).all()
    if not services:
        await state.clear(); await c.message.answer('Услуги пока не настроены.'); await c.answer(); return
    await state.update_data(consent_text=config.CONSENT)
    await state.set_state(Form.service)
    await c.message.answer('Выберите услугу:', reply_markup=kb([[(x.name, f'service:{x.id}')] for x in services]))
    await c.answer()

@r.callback_query(Form.service, F.data.startswith('service:'))
async def service(c: CallbackQuery, state: FSMContext):
    async with sessions() as s: item = await s.get(Service, int(c.data.split(':')[1]))
    if not item or not item.active: await c.answer('Услуга недоступна', show_alert=True); return
    await state.update_data(service=item.name)
    await state.set_state(Form.answer)
    await c.message.answer(E(item.question)); await c.answer()

async def text_step(m, state, field, next_state, prompt, limit=1000):
    try: value = clean(m.text, 'Ответ', limit)
    except ValueError as exc: await m.answer(str(exc)); return
    await state.update_data(**{field:value}); await state.set_state(next_state); await m.answer(prompt)

@r.message(Form.answer)
async def answer(m: Message, state: FSMContext): await text_step(m,state,'answer',Form.name,'Как вас зовут?',1000)
@r.message(Form.name)
async def name(m: Message, state: FSMContext):
    try: value=clean(m.text,'Имя',100)
    except ValueError as exc: await m.answer(str(exc)); return
    await state.update_data(name=value); await state.set_state(Form.phone)
    await m.answer('Отправьте свой телефон кнопкой или введите вручную:', reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text='Поделиться телефоном',request_contact=True)]],resize_keyboard=True,one_time_keyboard=True))
@r.message(Form.phone)
async def number(m: Message, state: FSMContext):
    if m.contact and m.contact.user_id != m.from_user.id:
        await m.answer('Отправьте свой контакт или введите номер вручную.'); return
    try: value=phone(m.contact.phone_number if m.contact else m.text)
    except ValueError as exc: await m.answer(str(exc)); return
    await state.update_data(phone=value); await state.set_state(Form.comment)
    await m.answer('Добавьте комментарий или отправьте «-», чтобы пропустить.',reply_markup=ReplyKeyboardRemove())
@r.message(Form.comment)
async def comment_client(m: Message,state: FSMContext):
    try: value=clean(m.text,'Комментарий',1000)
    except ValueError as exc: await m.answer(str(exc)); return
    await state.update_data(comment='' if value == '-' else value); await state.set_state(Form.photo)
    await m.answer('Пришлите фото или отправьте «-», чтобы пропустить.')
@r.message(Form.photo)
async def photo(m: Message,state: FSMContext):
    if not m.photo and m.text != '-': await m.answer('Пришлите фото или «-».'); return
    await state.update_data(photo=m.photo[-1].file_id if m.photo else None)
    d=await state.get_data(); await state.set_state(Form.confirm)
    await m.answer(f'Проверьте заявку:\nУслуга: {E(d["service"])}\nЗапрос: {E(d["answer"])}\nИмя: {E(d["name"])}\nТелефон: {E(d["phone"])}\nКомментарий: {E(d["comment"] or "—")}\nФото: {"да" if d["photo"] else "нет"}',reply_markup=kb([[('Отправить','submit'),('Отменить','cancel_form')]]))
@r.callback_query(Form.confirm, F.data == 'cancel_form')
async def cancel_form(c: CallbackQuery,state: FSMContext):
    await state.clear(); await c.message.edit_reply_markup(reply_markup=None); await c.message.answer('Заявка отменена.'); await c.answer()
@r.callback_query(Form.confirm, F.data == 'submit')
async def submit(c: CallbackQuery,state: FSMContext,bot: Bot):
    d=await state.get_data(); await state.clear()
    async with sessions() as s:
        lead=Lead(user_id=c.from_user.id,source='telegram',**d); s.add(lead); await s.commit()
    await c.message.edit_reply_markup(reply_markup=None)
    await c.message.answer(f'Заявка №{lead.id} принята.'); await c.answer()
    await notify(bot,lead)

@r.callback_query(F.data == 'mine')
async def mine(c: CallbackQuery):
    async with sessions() as s: leads=(await s.scalars(select(Lead).where(Lead.user_id==c.from_user.id).order_by(Lead.id.desc()).limit(30))).all()
    await c.message.answer('\n'.join(f'№{x.id} • {E(x.service)} • {E(x.status)}' for x in leads) or 'У вас пока нет заявок.'); await c.answer()

@r.callback_query(F.data.startswith('list:'))
async def listing(c: CallbackQuery):
    if not await require_manager(c.from_user.id): await c.answer('Нет доступа',show_alert=True); return
    offset=max(0,int(c.data.split(':')[1]))
    async with sessions() as s: leads=(await s.scalars(select(Lead).order_by(Lead.id.desc()).offset(offset).limit(10))).all()
    rows=[[(f'№{x.id} • {x.status} • {x.service[:25]}',f'lead:{x.id}')] for x in leads]
    nav=[]
    if offset: nav.append(('←',f'list:{max(0,offset-10)}'))
    if len(leads)==10: nav.append(('→',f'list:{offset+10}'))
    if nav: rows.append(nav)
    rows.append([('Поиск по номеру','search')])
    await c.message.answer('Заявки:' if leads else 'Заявок нет.',reply_markup=kb(rows)); await c.answer()

@r.callback_query(F.data.startswith('lead:'))
async def show_lead(c: CallbackQuery,bot: Bot):
    if not await require_manager(c.from_user.id): await c.answer('Нет доступа',show_alert=True); return
    async with sessions() as s: lead=await s.get(Lead,int(c.data.split(':')[1]))
    if not lead: await c.answer('Не найдена',show_alert=True); return
    await c.message.answer(detail(lead),reply_markup=lead_kb(lead.id))
    if lead.photo: await bot.send_photo(c.from_user.id,lead.photo,caption=f'Фото к заявке №{lead.id}')
    await c.answer()
@r.callback_query(F.data.startswith('st:'))
async def status(c: CallbackQuery):
    if not await require_manager(c.from_user.id): await c.answer('Нет доступа',show_alert=True); return
    _,lid,idx=c.data.split(':')
    if not idx.isdigit() or int(idx)>=len(STATUSES): await c.answer('Ошибка'); return
    async with sessions() as s:
        lead=await s.get(Lead,int(lid))
        if not lead: await c.answer('Не найдена'); return
        lead.status=STATUSES[int(idx)]; await s.commit()
    await c.message.edit_text(detail(lead),reply_markup=lead_kb(lead.id)); await c.answer('Статус изменён')
@r.callback_query(F.data == 'stats')
async def stats(c: CallbackQuery):
    if not await require_manager(c.from_user.id): await c.answer('Нет доступа',show_alert=True); return
    async with sessions() as s: rows=(await s.execute(select(Lead.status,func.count(Lead.id)).group_by(Lead.status))).all()
    await c.message.answer('Статистика:\n'+'\n'.join(f'{E(k)}: {v}' for k,v in rows) if rows else 'Заявок пока нет.'); await c.answer()
@r.callback_query(F.data == 'search')
async def search(c: CallbackQuery,state: FSMContext):
    if not await require_manager(c.from_user.id): await c.answer('Нет доступа',show_alert=True); return
    await state.set_state(Manage.search); await c.message.answer('Введите номер заявки:'); await c.answer()
@r.message(Manage.search)
async def search_result(m: Message,state: FSMContext):
    if not await require_manager(m.from_user.id): await state.clear(); return
    if not m.text or not m.text.isdigit(): await m.answer('Введите номер цифрами.'); return
    async with sessions() as s: lead=await s.get(Lead,int(m.text))
    await state.clear()
    await m.answer(detail(lead),reply_markup=lead_kb(lead.id)) if lead else await m.answer('Заявка не найдена.')
@r.callback_query(F.data.startswith('comment:'))
async def add_comment(c: CallbackQuery,state: FSMContext):
    if not await require_manager(c.from_user.id): await c.answer('Нет доступа',show_alert=True); return
    await state.update_data(lead_id=int(c.data.split(':')[1])); await state.set_state(Manage.comment); await c.message.answer('Введите комментарий менеджера:'); await c.answer()
@r.message(Manage.comment)
async def save_comment(m: Message,state: FSMContext):
    if not await require_manager(m.from_user.id): await state.clear(); return
    try: value=clean(m.text,'Комментарий',1000)
    except ValueError as exc: await m.answer(str(exc)); return
    data=await state.get_data()
    async with sessions() as s:
        lead=await s.get(Lead,data['lead_id'])
        if lead: lead.manager_comment=value; await s.commit()
    await state.clear(); await m.answer('Комментарий сохранён.' if lead else 'Заявка не найдена.')
@r.callback_query(F.data.startswith('assign:'))
async def assign(c: CallbackQuery):
    if not await require_manager(c.from_user.id): await c.answer('Нет доступа',show_alert=True); return
    lid=int(c.data.split(':')[1])
    async with sessions() as s: ids=set((await s.scalars(select(Manager.telegram_id))).all()) | config.ADMINS
    await c.message.answer('Выберите ответственного:',reply_markup=kb([[(str(i),f'setassignee:{lid}:{i}')] for i in sorted(ids)])); await c.answer()
@r.callback_query(F.data.startswith('setassignee:'))
async def set_assignee(c: CallbackQuery):
    if not await require_manager(c.from_user.id): await c.answer('Нет доступа',show_alert=True); return
    _,lid,uid=c.data.split(':'); uid=int(uid)
    if not await require_manager(uid): await c.answer('Менеджер больше недоступен'); return
    async with sessions() as s:
        lead=await s.get(Lead,int(lid))
        if lead: lead.assignee=uid; await s.commit()
    await c.message.edit_text('Ответственный назначен.' if lead else 'Заявка не найдена.'); await c.answer()

@r.callback_query(F.data == 'admin')
async def admin(c: CallbackQuery):
    if c.from_user.id not in config.ADMINS: await c.answer('Нет доступа',show_alert=True); return
    await c.message.answer('Управление:',reply_markup=kb([[('Услуги','admin_services')],[('Добавить менеджера','manager_add'),('Удалить менеджера','manager_remove')],[('Список менеджеров','managers')],[('Изменить приветствие','greeting')]])); await c.answer()
@r.callback_query(F.data == 'admin_services')
async def admin_services(c: CallbackQuery):
    if c.from_user.id not in config.ADMINS: await c.answer('Нет доступа'); return
    async with sessions() as s: items=(await s.scalars(select(Service).order_by(Service.id))).all()
    rows=[[(f'{"✅" if x.active else "⏸"} {x.name}',f'toggle:{x.id}'),('Вопрос',f'question:{x.id}')] for x in items]
    rows.append([('Добавить услугу','service_add')])
    await c.message.answer('Нажмите на услугу для включения или отключения:',reply_markup=kb(rows)); await c.answer()
@r.callback_query(F.data.startswith('toggle:'))
async def toggle(c: CallbackQuery):
    if c.from_user.id not in config.ADMINS: await c.answer('Нет доступа'); return
    async with sessions() as s:
        item=await s.get(Service,int(c.data.split(':')[1]))
        if item: item.active=not item.active; await s.commit()
    await c.answer('Сохранено' if item else 'Не найдено'); await c.message.answer('Обновите список услуг через меню «Управление».')
@r.callback_query(F.data.startswith('question:'))
async def question(c: CallbackQuery,state: FSMContext):
    if c.from_user.id not in config.ADMINS: await c.answer('Нет доступа'); return
    await state.update_data(service_id=int(c.data.split(':')[1])); await state.set_state(Manage.question); await c.message.answer('Введите вопрос для этой услуги:'); await c.answer()
@r.callback_query(F.data.in_({'service_add','manager_add','manager_remove','greeting'}))
async def admin_input(c: CallbackQuery,state: FSMContext):
    if c.from_user.id not in config.ADMINS: await c.answer('Нет доступа'); return
    mapping={'service_add':(Manage.service_add,'Введите название новой услуги:'),'manager_add':(Manage.manager_add,'Введите Telegram ID менеджера:'),'manager_remove':(Manage.manager_remove,'Введите Telegram ID менеджера для удаления:'),'greeting':(Manage.greeting,'Введите новое приветствие:')}
    target,prompt=mapping[c.data]; await state.set_state(target); await c.message.answer(prompt); await c.answer()
@r.callback_query(F.data == 'managers')
async def managers(c: CallbackQuery):
    if c.from_user.id not in config.ADMINS: await c.answer('Нет доступа'); return
    async with sessions() as s: ids=(await s.scalars(select(Manager.telegram_id))).all()
    await c.message.answer('Менеджеры: '+(', '.join(map(str,ids)) or 'нет')+'\nАдминистраторы: '+', '.join(map(str,sorted(config.ADMINS)))); await c.answer()
@r.message(Manage.service_add)
async def add_service(m: Message,state: FSMContext):
    if m.from_user.id not in config.ADMINS: await state.clear(); return
    try: value=clean(m.text,'Название',100)
    except ValueError as exc: await m.answer(str(exc)); return
    async with sessions() as s:
        if await s.scalar(select(Service).where(Service.name==value)): await m.answer('Такая услуга уже есть.'); return
        s.add(Service(name=value)); await s.commit()
    await state.clear(); await m.answer('Услуга добавлена. Вопрос можно изменить в управлении услугами.')
@r.message(Manage.question)
async def save_question(m: Message,state: FSMContext):
    if m.from_user.id not in config.ADMINS: await state.clear(); return
    try: value=clean(m.text,'Вопрос',300)
    except ValueError as exc: await m.answer(str(exc)); return
    d=await state.get_data()
    async with sessions() as s:
        item=await s.get(Service,d['service_id'])
        if item: item.question=value; await s.commit()
    await state.clear(); await m.answer('Вопрос сохранён.' if item else 'Услуга не найдена.')
@r.message(Manage.manager_add, F.text)
@r.message(Manage.manager_remove, F.text)
async def save_manager(m: Message,state: FSMContext):
    if m.from_user.id not in config.ADMINS: await state.clear(); return
    if not m.text.isdigit() or not 0 < int(m.text) < 2**63: await m.answer('Введите корректный числовой Telegram ID.'); return
    uid=int(m.text); action=await state.get_state()
    async with sessions() as s:
        existing=await s.get(Manager,uid)
        if action==Manage.manager_add.state and not existing: s.add(Manager(telegram_id=uid))
        if action==Manage.manager_remove.state and existing: await s.delete(existing)
        await s.commit()
    await state.clear(); await m.answer('Список менеджеров обновлён. Менеджер должен открыть бота и нажать /start.')
@r.message(Manage.greeting)
async def save_greeting(m: Message,state: FSMContext):
    if m.from_user.id not in config.ADMINS: await state.clear(); return
    try: value=clean(m.text,'Приветствие',1000)
    except ValueError as exc: await m.answer(str(exc)); return
    async with sessions() as s:
        item=await s.get(Setting,'greeting')
        if item: item.value=value
        else: s.add(Setting(key='greeting',value=value))
        await s.commit()
    await state.clear(); await m.answer('Приветствие сохранено.')

async def api_lead(request):
    if not config.SECRET or not secrets.compare_digest(request.headers.get('X-API-Key','').encode(),config.SECRET.encode()):
        return web.json_response({'error':'unauthorized'},status=401)
    try:
        d=await request.json()
        if not isinstance(d,dict): raise ValueError('Ожидается объект JSON')
        if d.get('consent') is not True: raise ValueError('Необходимо согласие')
        data={'name':clean(d.get('name'),'Имя',100),'phone':phone(d.get('phone')),'service':clean(d.get('service'),'Услуга',100),'answer':clean(d.get('answer','-'),'Запрос',1000),'comment':clean(d.get('comment',''),'Комментарий',1000,0),'consent_text':config.CONSENT,'source':'website'}
    except (ValueError,TypeError):
        return web.json_response({'error':'Проверьте поля и согласие'},status=400)
    async with sessions() as s:
        lead=Lead(**data); s.add(lead); await s.commit()
    await notify(request.app['bot'],lead)
    return web.json_response({'id':lead.id,'status':lead.status},status=201)

async def main():
    if not config.TOKEN or not config.ADMINS: raise RuntimeError('Заполните BOT_TOKEN и ADMIN_IDS в .env')
    if not config.CONSENT or 'необходимо заполнить' in config.CONSENT: raise RuntimeError('Заполните реальный текст CONSENT_TEXT в .env')
    if len(config.SECRET)<32 or config.SECRET=='replace-with-long-random-secret': raise RuntimeError('Задайте уникальный API_SECRET длиной не менее 32 символов')
    await init_db(engine,sessions)
    bot=Bot(config.TOKEN,default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp=Dispatcher(); dp.include_router(r)
    # Все сообщения и кнопки обслуживаются только в личном чате.
    r.message.filter(F.chat.type == ChatType.PRIVATE)
    r.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)
    app=web.Application(client_max_size=16*1024); app['bot']=bot; app.router.add_post('/api/leads',api_lead)
    runner=web.AppRunner(app); await runner.setup(); await web.TCPSite(runner,config.HOST,config.PORT).start()
    try: await dp.start_polling(bot)
    finally: await runner.cleanup(); await bot.session.close(); await engine.dispose()

if __name__ == '__main__': asyncio.run(main())
