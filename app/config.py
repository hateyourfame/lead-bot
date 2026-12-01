import os
from dotenv import load_dotenv
load_dotenv()
TOKEN = os.getenv('BOT_TOKEN', '')
ADMINS = {int(x.strip()) for x in os.getenv('ADMIN_IDS', '').split(',') if x.strip()}
DB_URL = os.getenv('DATABASE_URL', 'sqlite+aiosqlite:///./leadbot.db')
SECRET = os.getenv('API_SECRET', '')
HOST = os.getenv('API_HOST', '127.0.0.1')
PORT = int(os.getenv('API_PORT', '8080'))
CONSENT = os.getenv('CONSENT_TEXT', '')
