import hmac
import json
import os
import uuid
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit
from flask import Blueprint, jsonify, request, render_template
from werkzeug.exceptions import HTTPException
from psycopg2.extras import Json
from .db import connect
from .engine import money, signature, validate_allocations

bp=Blueprint('nivel2',__name__,url_prefix='/nivel2',template_folder='templates')

@bp.before_request
def protect():
    expected=os.environ.get('NIVEL2_ACCESS_TOKEN','')
    auth=request.authorization
    if not expected: return jsonify(error='Nivel 2 pendiente de configurar acceso'),503
    if not auth or auth.username!='nivel2' or not hmac.compare_digest(auth.password or '',expected):
        return ('Acceso al Nivel 2',401,{'WWW-Authenticate':'Basic realm="Nivel 2", charset="UTF-8"'})
    if request.method not in ('GET','HEAD','OPTIONS'):
        origin=request.headers.get('Origin')
        if request.headers.get('X-Nivel2-Request')!='1' or not request.is_json or (origin and urlsplit(origin).netloc!=request.host):
            return jsonify(error='Solicitud no permitida'),403

@bp.after_request
def private(response):
    response.headers['Cache-Control']='no-store'
    return response

@bp.errorhandler(ValueError)
def invalid(exc): return jsonify(error=str(exc)),400

@bp.errorhandler(Exception)
def failed(exc):
    if isinstance(exc, HTTPException): return exc
    print('Nivel2 request error:',type(exc).__name__,flush=True)
    return jsonify(error='Nivel 2 no disponible; revisa configuración, migraciones y conexión PostgreSQL'),503

@bp.get('')
@bp.get('/')
def index(): return render_template('nivel2.html')

@bp.get('/api/matrix')
def matrix():
    with connect() as c,c.cursor() as q:
        q.execute("SELECT * FROM n2_values ORDER BY CASE code WHEN 'experiencial' THEN 1 WHEN 'hedonismo' THEN 2 WHEN 'creativo' THEN 3 WHEN 'responsabilidad' THEN 4 ELSE 5 END"); values=q.fetchall()
        q.execute('SELECT * FROM n2_units WHERE deleted_at IS NULL ORDER BY id'); units=q.fetchall()
        q.execute('SELECT c.* FROM n2_components c JOIN n2_units u ON u.id=c.unit_id WHERE u.deleted_at IS NULL ORDER BY c.id'); components=q.fetchall()
    for unit in units: unit['components']=[x for x in components if x['unit_id']==unit['id']]
    return jsonify(values=values,units=units)

def optional_number(v,maximum=None):
    if v is None or v=='': return None
    result=money(v)
    if maximum is not None and result>maximum: raise ValueError('Valor fuera de rango')
    return result

@bp.post('/api/units')
def save_unit():
    data=request.get_json(); uid=data.get('id') or 'U-'+str(uuid.uuid4())
    name=str(data.get('name','')).strip()
    if not name or len(name)>250: raise ValueError('Nombre obligatorio (máximo 250 caracteres)')
    kind=data.get('cost_kind')
    if kind not in ('fixed','variable','unknown'): raise ValueError('Tipo de coste inválido')
    cost=optional_number(data.get('standard_cost'))
    if kind=='unknown': cost=None
    if kind=='fixed' and cost is None: raise ValueError('Indica el coste fijo')
    satisfaction=optional_number(data.get('satisfaction'),10); hours=optional_number(data.get('hours'))
    components=data.get('components',[])
    if len(components)>50: raise ValueError('Máximo 50 componentes')
    for component in components:
        if not str(component.get('name','')).strip(): raise ValueError('Nombre de componente obligatorio')
        component['cost']=optional_number(component.get('cost'))
    if components and kind=='fixed':
        if any(x['cost'] is None for x in components) or sum(x['cost'] for x in components)!=cost:
            raise ValueError('Los componentes deben sumar la UGE fija; usa variable/desconocido si faltan importes')
    with connect() as c,c.cursor() as q:
        q.execute('SELECT pg_advisory_xact_lock(26251103)')
        q.execute('SELECT * FROM n2_values WHERE code=%s',(data.get('value_code'),)); value=q.fetchone()
        if not value: raise ValueError('Valor personal inválido')
        if not value['experiential'] and (satisfaction is not None or hours is not None): raise ValueError('Esta categoría no registra satisfacción ni tiempo')
        q.execute('SELECT * FROM n2_units WHERE id=%s FOR UPDATE',(uid,)); old=q.fetchone()
        if old and old['deleted_at'] is not None: return jsonify(error='Esta unidad fue eliminada de la matriz'),409
        if old and old['version']!=data.get('version'): return jsonify(error='La unidad cambió; vuelve a cargarla'),409
        if old and old['value_code']!=data['value_code']: raise ValueError('La categoría de una unidad es permanente; crea otra unidad')
        q.execute('''INSERT INTO n2_units(id,value_code,name,cost_kind,standard_cost,satisfaction,hours,time_note,description) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,cost_kind=EXCLUDED.cost_kind,standard_cost=EXCLUDED.standard_cost,satisfaction=EXCLUDED.satisfaction,hours=EXCLUDED.hours,time_note=EXCLUDED.time_note,description=EXCLUDED.description,version=n2_units.version+1''',
          (uid,data['value_code'],name,kind,cost,satisfaction,hours,str(data.get('time_note',''))[:2000],str(data.get('description',''))[:4000]))
        q.execute('DELETE FROM n2_components WHERE unit_id=%s',(uid,))
        for x in components: q.execute('INSERT INTO n2_components(unit_id,name,cost) VALUES (%s,%s,%s)',(uid,str(x['name'])[:250],x['cost']))
    return jsonify(id=uid)


@bp.post('/api/units/<uid>/delete')
def delete_unit(uid):
    data=request.get_json()
    with connect() as c,c.cursor() as q:
        # Serialize with confirmations, edits and the import's write phase.
        q.execute('SELECT pg_advisory_xact_lock(26251103)')
        q.execute('SELECT * FROM n2_units WHERE id=%s FOR UPDATE',(uid,))
        unit=q.fetchone()
        if not unit: return jsonify(error='Unidad inexistente'),404
        if unit['deleted_at'] is not None: return jsonify(status='deleted')
        if unit['version']!=data.get('version'):
            return jsonify(error='La unidad cambió; recarga la matriz antes de eliminarla'),409
        q.execute('UPDATE n2_units SET deleted_at=now(),version=version+1 WHERE id=%s',(uid,))
        q.execute('DELETE FROM n2_rules WHERE unit_id=%s',(uid,))
        # Confirmed/review history remains intact. Only unconfirmed suggestions reset.
        q.execute("""UPDATE n2_transactions SET status='pending',confidence=0,
          reason='La unidad propuesta fue eliminada; selecciona otra actividad',version=version+1
          WHERE status='proposed' AND id IN (SELECT transaction_id FROM n2_allocations WHERE unit_id=%s)
          RETURNING id""",(uid,))
        pending=[row['id'] for row in q.fetchall()]
        if pending:
            q.execute('DELETE FROM n2_allocations WHERE transaction_id=ANY(%s)',(pending,))
        q.execute("""INSERT INTO n2_corrections(action,before_data,after_data)
          VALUES ('unit_deleted',%s,%s)""",
          (Json({'unit_id':uid,'name':unit['name'],'value_code':unit['value_code'],'version':unit['version']}),
           Json({'removed_from_matrix':True,'reset_proposals':pending})))
    return jsonify(status='deleted',reset_proposals=len(pending))

def period():
    start=date.fromisoformat(request.args.get('start',date.today().replace(day=1).isoformat()))
    end=date.fromisoformat(request.args.get('end',date.today().isoformat()))
    if end<start: raise ValueError('Periodo inválido')
    return start,end

@bp.get('/api/transactions')
def transactions():
    start,end=period(); page=max(1,int(request.args.get('page',1))); status=request.args.get('status','all')
    clause=" AND t.status IN ('pending','proposed','review') AND NOT t.deleted" if status=='pending' else ''
    if status=='excluded': clause=" AND t.status='excluded' AND NOT t.deleted"
    if status=='interpreted': clause=" AND t.status IN ('pending','proposed','confirmed','review') AND NOT t.deleted AND t.eligible"
    ordering="CASE WHEN t.status IN ('proposed','confirmed') OR EXISTS (SELECT 1 FROM n2_allocations a WHERE a.transaction_id=t.id) THEN 0 ELSE 1 END," if status=='interpreted' else ''
    with connect() as c,c.cursor() as q:
        q.execute('SELECT count(*) AS count FROM n2_transactions t WHERE occurred_on BETWEEN %s AND %s'+clause,(start,end)); count=q.fetchone()['count']
        q.execute('SELECT t.* FROM n2_transactions t WHERE occurred_on BETWEEN %s AND %s'+clause+' ORDER BY '+ordering+'occurred_on DESC,id DESC LIMIT 100 OFFSET %s',(start,end,(page-1)*100)); rows=q.fetchall()
        for t in rows:
            t.pop('raw');t['occurred_on']=t['occurred_on'].isoformat()
            q.execute('SELECT a.*,u.name,u.value_code,(u.deleted_at IS NOT NULL) AS unit_deleted FROM n2_allocations a JOIN n2_units u ON u.id=a.unit_id WHERE transaction_id=%s',(t['id'],));t['allocations']=q.fetchall()
            q.execute("SELECT after_data->'sources' AS sources FROM n2_corrections WHERE transaction_id=%s AND action='ai_interpretation' ORDER BY id DESC LIMIT 1",(t['id'],))
            evidence=q.fetchone();t['sources']=(evidence['sources'] or []) if evidence else []
    return jsonify(items=rows,total=count,page=page)

@bp.post('/api/transactions/<int:tid>/confirm')
def confirm(tid):
    data=request.get_json(); rows=data.get('allocations',[])
    with connect() as c,c.cursor() as q:
        q.execute('SELECT pg_advisory_xact_lock(26251103)')
        q.execute('SELECT * FROM n2_transactions WHERE id=%s FOR UPDATE',(tid,)); tx=q.fetchone()
        if not tx: return jsonify(error='Movimiento inexistente'),404
        if data.get('version')!=tx['version']: return jsonify(error='El movimiento cambió; vuelve a cargarlo'),409
        if tx['deleted'] or not tx['eligible']: raise ValueError('Este movimiento no es un gasto elegible')
        q.execute('SELECT id FROM n2_units WHERE deleted_at IS NULL'); ids={r['id'] for r in q.fetchall()}
        exclude=data.get('exclude') is True
        if not exclude: validate_allocations(rows,tx['amount'],ids)
        else: rows=[]
        q.execute('SELECT unit_id,amount,obligation FROM n2_allocations WHERE transaction_id=%s',(tid,)); previous=q.fetchall()
        before={'status':tx['status'],'allocations':[{**r,'amount':str(r['amount'])} for r in previous]}
        q.execute('DELETE FROM n2_allocations WHERE transaction_id=%s',(tid,))
        for row in rows: q.execute('INSERT INTO n2_allocations(transaction_id,unit_id,amount,obligation) VALUES (%s,%s,%s,%s)',(tid,row['unit_id'],money(row['amount']),row['obligation']))
        new_status='excluded' if exclude else 'confirmed'
        q.execute('UPDATE n2_transactions SET status=%s,confidence=1,reason=%s,version=version+1 WHERE id=%s',(new_status,'Confirmado por el usuario',tid))
        q.execute('INSERT INTO n2_corrections(transaction_id,action,before_data,after_data) VALUES (%s,%s,%s,%s)',(tid,'user_correction',Json(before),Json({'status':new_status,'allocations':rows})))
        if len(rows)==1:
            row=rows[0]
            q.execute('''INSERT INTO n2_rules(signature,unit_id,obligation) VALUES (%s,%s,%s) ON CONFLICT(signature) DO UPDATE SET unit_id=EXCLUDED.unit_id,obligation=EXCLUDED.obligation,confirmations=n2_rules.confirmations+1,updated_at=now()''',(signature(tx),row['unit_id'],row['obligation']))
        else: q.execute('DELETE FROM n2_rules WHERE signature=%s',(signature(tx),))
    return jsonify(status=new_status)

@bp.get('/api/summary')
def summary():
    start,end=period()
    with connect() as c,c.cursor() as q:
        q.execute('''SELECT u.value_code,u.id AS unit_id,u.name,t.currency,a.obligation,sum(a.amount) AS amount FROM n2_allocations a
          JOIN n2_transactions t ON t.id=a.transaction_id JOIN n2_units u ON u.id=a.unit_id
          WHERE t.status='confirmed' AND t.deleted=false AND t.eligible AND t.occurred_on BETWEEN %s AND %s
          GROUP BY u.value_code,u.id,u.name,t.currency,a.obligation ORDER BY u.value_code,u.name''',(start,end)); rows=q.fetchall()
        q.execute("SELECT status,currency,count(*) AS count,sum(amount) AS amount FROM n2_transactions WHERE occurred_on BETWEEN %s AND %s AND deleted=false GROUP BY status,currency",(start,end)); coverage=q.fetchall()
    return jsonify(items=rows,coverage=coverage)

@bp.get('/api/sync-status')
def sync_status():
    with connect() as c,c.cursor() as q:
        q.execute('SELECT * FROM n2_sync_runs ORDER BY id DESC LIMIT 10'); rows=q.fetchall()
        q.execute("SELECT key,value FROM n2_state WHERE key IN ('interpretation_mode','monthly_fixed_catalog','last_interpretation_period')")
        state={r['key']:r['value'] for r in q.fetchall()}
        q.execute("SELECT count(*) AS count FROM n2_transactions WHERE fixed_recurrence_id IS NOT NULL AND NOT deleted")
        excluded=q.fetchone()['count']
        last_period=json.loads(state.get('last_interpretation_period','null'))
        if not last_period:
            q.execute("SELECT date_trunc('month',min(occurred_on))::date AS start,(date_trunc('month',max(occurred_on))+interval '1 month - 1 day')::date AS end FROM n2_transactions WHERE status IN ('proposed','confirmed') AND NOT deleted AND eligible")
            bounds=q.fetchone()
            if bounds['start']: last_period={k:v.isoformat() for k,v in bounds.items()}
    return jsonify(runs=rows,last_interpretation_period=last_period,interpretation_paused=state.get('interpretation_mode')=='paused',
                   monthly_fixed_catalog=json.loads(state.get('monthly_fixed_catalog','[]')),fixed_excluded=excluded)


@bp.post('/api/interpretations/reset')
def reset_interpretations():
    if request.get_json().get('confirmation')!='REINICIAR INTERPRETACIONES':
        return jsonify(error='Confirmación de reinicio requerida'),400
    with connect() as c,c.cursor() as q:
        q.execute('SELECT pg_advisory_xact_lock(26251103)')
        q.execute("SELECT value FROM n2_state WHERE key='monthly_fixed_catalog'")
        if not q.fetchone(): return jsonify(error='Espera a que termine la sincronización de gastos fijos'),409
        q.execute('SELECT count(*) AS count FROM n2_allocations'); removed=q.fetchone()['count']
        q.execute('DELETE FROM n2_allocations')
        q.execute('DELETE FROM n2_rules')
        # Remove prior transaction interpretations, including confirmed ones, as requested.
        # Keep matrix-deletion audit records; they are independent of interpretations.
        q.execute('DELETE FROM n2_corrections WHERE transaction_id IS NOT NULL')
        q.execute("""UPDATE n2_transactions SET
          eligible=(NOT deleted AND movement_type='withdrawal' AND
            ((source_id='1' AND destination_id='2') OR (source_id='6' AND destination_id='7'))
            AND fixed_recurrence_id IS NULL),
          confidence=0,version=version+1,updated_at=now()""")
        q.execute("""UPDATE n2_transactions SET status=CASE WHEN eligible THEN 'pending' ELSE 'excluded' END,
          reason=CASE WHEN fixed_recurrence_id IS NOT NULL THEN reason
            WHEN eligible THEN 'Pendiente de interpretar tras el reinicio'
            ELSE 'No elegible: movimiento eliminado, ingreso, transferencia o cuenta fuera del ámbito' END""")
        q.execute("INSERT INTO n2_state VALUES ('interpretation_mode','paused') ON CONFLICT(key) DO UPDATE SET value='paused'")
        q.execute("INSERT INTO n2_corrections(action,before_data,after_data) VALUES ('interpretation_reset','{}',%s)",
                  (Json({'removed_allocations':removed,'automatic_interpretation':'paused'}),))
        q.execute('SELECT status,count(*) AS count FROM n2_transactions WHERE NOT deleted GROUP BY status'); counts=q.fetchall()
    return jsonify(status='reset',removed_allocations=removed,counts=counts,interpretation_paused=True)

@bp.post('/api/interpretations/propose')
def propose_interpretations():
    from .ai_batch import run_batch
    data=request.get_json()
    if not data.get('start') or not data.get('end'): raise ValueError('Selecciona el periodo a interpretar')
    start=date.fromisoformat(data['start']);end=date.fromisoformat(data['end'])
    if end<start: raise ValueError('Periodo inválido')
    after=int(data.get('after',0))
    if after<0: raise ValueError('Cursor inválido')
    return jsonify(run_batch(start,end,after))


@bp.post('/api/interpretations/reset-period')
def reset_period():
    data=request.get_json()
    if data.get('confirmation')!='REINICIAR INTERPRETACIONES': raise ValueError('Confirmación de reinicio requerida')
    start=date.fromisoformat(data['start']);end=date.fromisoformat(data['end'])
    if end<start: raise ValueError('Periodo inválido')
    with connect() as db,db.cursor() as q:
        q.execute('SELECT pg_advisory_xact_lock(26251103)')
        q.execute("SELECT value FROM n2_state WHERE key='monthly_fixed_catalog'")
        if not q.fetchone(): raise ValueError('Sincronización de gastos fijos pendiente')
        q.execute('SELECT * FROM n2_transactions WHERE occurred_on BETWEEN %s AND %s FOR UPDATE',(start,end))
        rows=q.fetchall();ids=[t['id'] for t in rows]
        q.execute('DELETE FROM n2_allocations WHERE transaction_id=ANY(%s)',(ids,))
        q.execute('DELETE FROM n2_corrections WHERE transaction_id=ANY(%s)',(ids,))
        q.execute('DELETE FROM n2_rules WHERE signature=ANY(%s)',([signature(t) for t in rows],))
        q.execute("""UPDATE n2_transactions SET status=CASE WHEN eligible AND NOT deleted AND fixed_recurrence_id IS NULL THEN 'pending' ELSE 'excluded' END,
            confidence=0,reason=CASE WHEN eligible AND NOT deleted AND fixed_recurrence_id IS NULL THEN 'Pendiente de interpretar con IA tras el reinicio' ELSE reason END,
            version=version+1,updated_at=now() WHERE id=ANY(%s)""",(ids,))
        q.execute("INSERT INTO n2_state VALUES ('interpretation_mode','paused') ON CONFLICT(key) DO UPDATE SET value='paused'")
        q.execute("INSERT INTO n2_state VALUES ('last_interpretation_period',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(json.dumps({'start':str(start),'end':str(end)}),))
    return jsonify(status='reset',start=str(start),end=str(end),movements=len(ids),interpretation_paused=True)

def register(app):
    if 'nivel2' in app.blueprints: return
    app.register_blueprint(bp)
    # This response hook affects ONLY Level 2, even if the base app enables CORS.
    def isolate_n2(response):
        if request.path == '/sandbox' and response.status_code == 200 and response.mimetype == 'text/html':
            html = response.get_data(as_text=True)
            link = '<a href="/nivel2" style="display:block;padding:12px 20px;background:#135d67;color:white;text-align:center;text-decoration:none">NIVEL 2 — GASTAR CON SENTIDO →</a>'
            import re
            html = re.sub(r'(<body[^>]*>)', lambda m: m.group(1) + link, html, count=1, flags=re.I)
            response.set_data(html)
        if request.path.startswith('/nivel2'):
            for key in list(response.headers):
                if key[0].lower().startswith('access-control-'): del response.headers[key[0]]
            response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
        return response
    # Flask runs hooks in reverse registration order; strip CORS after base hooks.
    app.after_request_funcs.setdefault(None, []).insert(0, isolate_n2)
