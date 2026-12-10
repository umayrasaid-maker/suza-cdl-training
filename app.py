"""CDL Training Hub: Flask + SQLite. Set ADMIN_KEY and SECRET_KEY in production."""
import os, sqlite3, json, hmac, io
import qrcode
from datetime import datetime, timezone
from pathlib import Path
from flask import Flask, request, jsonify, send_from_directory, send_file, abort

ROOT = Path(__file__).parent
DB = Path(os.environ.get('CDL_DB_PATH', ROOT / 'data' / 'cdl.sqlite3'))
ADMIN_KEY = os.environ.get('ADMIN_KEY', '')
app = Flask(__name__, static_folder='static', static_url_path='')
app.config['MAX_CONTENT_LENGTH'] = 32 * 1024

def conn():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def init():
    with conn() as db:
        db.executescript('''
          CREATE TABLE IF NOT EXISTS trainings (id INTEGER PRIMARY KEY, date TEXT NOT NULL, topic TEXT NOT NULL, audience TEXT NOT NULL, original_hours INTEGER, output TEXT, facilitator TEXT, status TEXT NOT NULL DEFAULT 'open', capacity INTEGER NOT NULL DEFAULT 40, venue TEXT NOT NULL DEFAULT 'CDL Room', notes TEXT NOT NULL DEFAULT '');
          CREATE TABLE IF NOT EXISTS announcements (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, date TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
        ''')
        if db.execute('SELECT COUNT(*) FROM trainings').fetchone()[0] == 0:
            for item in json.loads((ROOT/'data'/'trainings.json').read_text()):
                db.execute('INSERT INTO trainings (id,date,topic,audience,original_hours,output,facilitator,venue) VALUES (?,?,?,?,?,?,?,?)', [*item, 'CDL Room'])
        name_map = {'Salim': 'Salim Juma', 'Umayra': 'Umayra M. Said', 'Ramadhan': 'Ramadhan Rai', 'Salum Simba': 'Salim Simba', 'ALL': 'Salim Juma, Umayra M. Said, Ramadhan Rai and Salim Simba'}
        for old, new in name_map.items():
            db.execute('UPDATE trainings SET facilitator=? WHERE facilitator=?', (new, old))
        db.execute("UPDATE trainings SET venue='CDL Room' WHERE venue IS NULL OR venue='' OR venue='Venue to be confirmed'")
        if db.execute('SELECT COUNT(*) FROM announcements').fetchone()[0] == 0:
            db.execute('INSERT INTO announcements (title,body,date) VALUES (?,?,?)', ('CDL Friday training programme', 'Explore the CDL 2026–2027 programme. Friday sessions run from 2:00 PM to 4:00 PM at CDL Room. Any extensions for longer workshops will be announced separately.', '2026-11-17'))

@app.get('/')
def home(): return send_from_directory(ROOT/'static', 'index.html')

@app.get('/api/trainings')
def trainings():
    with conn() as db:
        rows = db.execute('SELECT * FROM trainings ORDER BY date').fetchall()
    return jsonify([dict(x) for x in rows])


def registration_forms():
    entries = []
    for filename in ('form_links_01_06.json', 'form_links_07_12.json', 'form_links_13_19.json', 'form_links_20_26.json'):
        entries.extend(json.loads((ROOT / 'data' / filename).read_text()))
    return {int(x['id']): x['url'] for x in entries}

@app.get('/api/forms')
def forms():
    return jsonify(registration_forms())

@app.get('/api/qr/<int:training_id>.png')
def workshop_qr(training_id):
    url = registration_forms().get(training_id)
    if not url:
        abort(404)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color='black', back_color='white')
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    buffer.seek(0)
    return send_file(buffer, mimetype='image/png', download_name=f'cdl-registration-qr-{training_id}.png')


@app.get('/api/announcements')
def announcements():
    with conn() as db:
        return jsonify([dict(x) for x in db.execute('SELECT * FROM announcements WHERE active=1 ORDER BY date DESC, id DESC')])

def clean(value, limit): return str(value or '').strip()[:limit]

def authorized():
    supplied = request.headers.get('X-Admin-Key','')
    return bool(ADMIN_KEY) and hmac.compare_digest(supplied, ADMIN_KEY)

def denied(): return jsonify(error='Admin access denied. Configure ADMIN_KEY on the server.'),401

@app.patch('/api/admin/trainings/<int:tid>')
def edit_training(tid):
    if not authorized(): return denied()
    data=request.get_json(silent=True) or {}; allowed={'status','venue','notes'}
    fields={k:v for k,v in data.items() if k in allowed}
    if not fields:return jsonify(error='No editable fields provided.'),400
    if 'status' in fields and fields['status'] not in ('open','closed','cancelled'):return jsonify(error='Invalid status.'),400
    for k in ('venue','notes'):
        if k in fields:fields[k]=clean(fields[k],300)
    with conn() as db:
        cur=db.execute('UPDATE trainings SET '+','.join(f'{k}=?' for k in fields)+' WHERE id=?',(*fields.values(),tid))
        if not cur.rowcount:return jsonify(error='Not found.'),404
    return jsonify(success=True)

@app.post('/api/admin/announcements')
def add_announcement():
    if not authorized(): return denied()
    data=request.get_json(silent=True) or {}
    title=clean(data.get('title'),140);body=clean(data.get('body'),1000)
    if not title or not body:return jsonify(error='Title and text are required.'),400
    with conn() as db:
        db.execute('INSERT INTO announcements(title,body,date) VALUES (?,?,?)',(title,body,datetime.now(timezone.utc).date().isoformat()))
    return jsonify(success=True),201

@app.delete('/api/admin/announcements/<int:aid>')
def hide_announcement(aid):
    if not authorized():return denied()
    with conn() as db: db.execute('UPDATE announcements SET active=0 WHERE id=?',(aid,))
    return jsonify(success=True)


# CDL Live: anonymous browser-based audience polling.
import secrets
from flask import make_response
LIVE_OPTIONS = ['Writing emails and reports','Preparing lessons and presentations','Conducting research','Setting and marking assessments','Analysing data','Learning and studying']
def live_init():
    with conn() as db:
        db.executescript("""CREATE TABLE IF NOT EXISTS live_poll (id INTEGER PRIMARY KEY CHECK(id=1), question TEXT NOT NULL, options TEXT NOT NULL, opened INTEGER NOT NULL DEFAULT 1, round INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS live_votes (round INTEGER NOT NULL, voter TEXT NOT NULL, choice INTEGER NOT NULL, PRIMARY KEY(round,voter));""")
        db.execute('INSERT OR IGNORE INTO live_poll(id,question,options) VALUES(1,?,?)',('What task consumes most of your time at SUZA?',json.dumps(LIVE_OPTIONS)))
@app.get('/live')
@app.get('/live/present')
def live_page():
    return send_from_directory(ROOT/'static','live.html')
@app.get('/live/qr.png')
def live_qr():
    image=qrcode.make('https://suza-cdl-training.onrender.com/live')
    buffer=io.BytesIO(); image.save(buffer,format='PNG'); buffer.seek(0)
    return send_file(buffer,mimetype='image/png')
@app.get('/api/live')
def live_state():
    with conn() as db:
        p=db.execute('SELECT * FROM live_poll WHERE id=1').fetchone()
        options=json.loads(p['options']); counts=[0]*len(options)
        for row in db.execute('SELECT choice,COUNT(*) AS n FROM live_votes WHERE round=? GROUP BY choice',(p['round'],)):
            if 0<=row['choice']<len(counts): counts[row['choice']]=row['n']
        voted=db.execute('SELECT choice FROM live_votes WHERE round=? AND voter=?',(p['round'],request.cookies.get('cdl_live_voter',''))).fetchone()
    return jsonify(question=p['question'],options=options,counts=counts,opened=bool(p['opened']),round=p['round'],voted=voted['choice'] if voted else None)
@app.post('/api/live/vote')
def live_vote():
    d=request.get_json(silent=True) or {}; choice=d.get('choice')
    voter=request.cookies.get('cdl_live_voter')
    if not voter or len(voter)!=48: voter=secrets.token_hex(24)
    with conn() as db:
        db.execute('BEGIN IMMEDIATE')
        p=db.execute('SELECT * FROM live_poll WHERE id=1').fetchone()
        if not p['opened'] or d.get('round')!=p['round']: return jsonify(error='Poll closed or changed. Refresh.'),409
        if type(choice) is not int or not 0<=choice<len(json.loads(p['options'])): return jsonify(error='Invalid choice'),400
        db.execute('INSERT OR IGNORE INTO live_votes(round,voter,choice) VALUES(?,?,?)',(p['round'],voter,choice))
    response=make_response(jsonify(success=True)); response.set_cookie('cdl_live_voter',voter,max_age=86400*30,httponly=True,secure=True,samesite='Lax')
    return response
@app.post('/api/live/admin')
def live_admin():
    if not authorized(): return denied()
    d=request.get_json(silent=True) or {}
    action=d.get('action')
    with conn() as db:
        if action in ('open','close'): db.execute('UPDATE live_poll SET opened=? WHERE id=1',(int(action=='open'),))
        elif action=='new':
            question=clean(d.get('question'),250); options=d.get('options')
            if not question or not isinstance(options,list) or not 2<=len(options)<=10 or any(not isinstance(x,str) or not x.strip() for x in options): return jsonify(error='Enter a question and 2–10 options'),400
            db.execute('UPDATE live_poll SET question=?,options=?,round=round+1,opened=1 WHERE id=1',(question,json.dumps([clean(x,150) for x in options])))
        elif action=='reset': db.execute('UPDATE live_poll SET round=round+1,opened=1 WHERE id=1')
        else: return jsonify(error='Invalid action'),400
    return jsonify(success=True)

init()
live_init()
if __name__=='__main__':
    app.run(host=os.environ.get('HOST','127.0.0.1'),port=int(os.environ.get('PORT',5000)),debug=False)
