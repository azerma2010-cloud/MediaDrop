import os, asyncio, sqlite3, tempfile, logging, secrets
from pathlib import Path
from urllib.parse import urlsplit
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery, FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton
from yt_dlp import YoutubeDL

TOKEN=os.environ['BOT_TOKEN']
ADMIN=int(os.getenv('ADMIN_ID','0'))
LIMIT=49*1024*1024
bot=Bot(TOKEN); dp=Dispatcher(); sem=asyncio.Semaphore(2)
active=set(); pending={}
db=sqlite3.connect(os.getenv('DB_PATH','media.db'))
db.execute('CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, downloads INTEGER DEFAULT 0)')
db.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)'); db.commit()

def valid(url):
    try:
        p=urlsplit(url); h=p.hostname or ''
        return p.scheme=='https' and not p.username and not p.password and p.port in (None,443) and any(h==d or h.endswith('.'+d) for d in ('youtube.com','youtu.be','tiktok.com','instagram.com'))
    except ValueError: return False

@dp.message(CommandStart())
async def start(m:Message):
    db.execute('INSERT OR IGNORE INTO users(id) VALUES (?)',(m.from_user.id,)); db.commit()
    await m.answer('📥 MediaDrop\n\nОтправь HTTPS-ссылку на YouTube, TikTok или Instagram. Скачивай только материалы, на которые у тебя есть права или разрешение.\n\n/help — помощь')

@dp.message(Command('help'))
async def help_(m:Message):
    await m.answer('Отправь ссылку и выбери формат. Максимальный размер файла — 49 МБ. Закрытые публикации, плейлисты и трансляции не поддерживаются.')

@dp.message(Command('stats'))
async def stats(m:Message):
    if m.from_user.id!=ADMIN: return
    n,d=db.execute('SELECT COUNT(*),COALESCE(SUM(downloads),0) FROM users').fetchone()
    await m.answer(f'Пользователи: {n}\nЗагрузки: {d}')

@dp.message(Command('ad'))
async def ad(m:Message):
    if m.from_user.id!=ADMIN: return
    value=(m.text or '').partition(' ')[2][:1000]
    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',('ad',value)); db.commit()
    await m.answer('Реклама обновлена.' if value else 'Реклама отключена.')

@dp.message(F.text)
async def link(m:Message):
    url=m.text.strip()
    if not valid(url): return await m.answer('Пришли одну HTTPS-ссылку на поддерживаемую платформу.')
    key=secrets.token_hex(6); pending[m.from_user.id]=(key,url)
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f'MP4 {q}p',callback_data=f'd:{key}:{q}') for q in (480,720,1080)],[InlineKeyboardButton(text='MP3',callback_data=f'd:{key}:mp3')]])
    await m.answer('Выбери формат (качество зависит от источника):',reply_markup=kb)

def download(url,q,folder):
    opts={'outtmpl':str(Path(folder)/'media.%(ext)s'),'noplaylist':True,'max_filesize':LIMIT,'socket_timeout':20,'retries':1,'quiet':True,'restrictfilenames':True,'match_filter':lambda info,**kw: 'Live not supported' if info.get('is_live') else None}
    if q=='mp3': opts.update(format='bestaudio/best',postprocessors=[{'key':'FFmpegExtractAudio','preferredcodec':'mp3','preferredquality':'128'}])
    else: opts.update(format=f'bestvideo[height<={q}]+bestaudio/best[height<={q}]',merge_output_format='mp4',postprocessors=[{'key':'FFmpegVideoConvertor','preferedformat':'mp4'}])
    with YoutubeDL(opts) as y: y.download([url])
    files=list(Path(folder).glob('*.mp3' if q=='mp3' else '*.mp4'))
    if not files or files[0].stat().st_size>LIMIT: raise ValueError('size or format')
    return files[0]

@dp.callback_query(F.data.startswith('d:'))
async def choose(c:CallbackQuery):
    _,key,q=c.data.split(':'); uid=c.from_user.id
    if q not in ('480','720','1080','mp3') or pending.get(uid,('',))[0]!=key: return await c.answer('Отправь ссылку заново.',show_alert=True)
    if uid in active or len(active)>=6: return await c.answer('Сервер занят. Попробуй позже.',show_alert=True)
    _,url=pending.pop(uid); active.add(uid); await c.answer()
    try:
        status=await c.message.answer('⏳ Загрузка…')
        async with sem:
            with tempfile.TemporaryDirectory() as folder:
                path=await asyncio.to_thread(download,url,q,folder)
                if q=='mp3': await c.message.answer_audio(FSInputFile(path))
                else: await c.message.answer_video(FSInputFile(path))
        db.execute('INSERT OR IGNORE INTO users(id) VALUES (?)',(uid,)); db.execute('UPDATE users SET downloads=downloads+1 WHERE id=?',(uid,)); db.commit()
        await status.edit_text('Готово!')
        row=db.execute("SELECT value FROM settings WHERE key='ad'").fetchone()
        if row and row[0]: await c.message.answer('Реклама\n'+row[0])
    except Exception:
        logging.exception('Download failed'); await c.message.answer('Не удалось скачать видео. Попробуй другое качество или ссылку. Возможны ограничения платформы или размера файла.')
    finally: active.discard(uid)

async def main():
    from aiohttp import web
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
    logging.basicConfig(level=logging.INFO)
    secret=os.environ['WEBHOOK_SECRET']
    app=web.Application()
    async def health(request): return web.Response(text='MediaDrop OK')
    app.router.add_get('/',health)
    SimpleRequestHandler(dispatcher=dp,bot=bot,secret_token=secret,handle_in_background=True).register(app,path='/webhook')
    setup_application(app,dp,bot=bot)
    runner=web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','10000'))).start()
    try:
        await bot.set_webhook(os.environ['RENDER_EXTERNAL_URL'].rstrip('/')+'/webhook',secret_token=secret)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
if __name__=='__main__': asyncio.run(main())
