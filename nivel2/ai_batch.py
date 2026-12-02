"""Bounded AI batches; optimistic validation prevents overwriting concurrent edits."""
import json
from psycopg2.extras import Json
from .db import connect
from .ai import classify

def run_batch(start,end,after=0):
    with connect() as db,db.cursor() as q:
        q.execute('SELECT pg_advisory_xact_lock(26251103)')
        q.execute("SELECT value FROM n2_state WHERE key='monthly_fixed_catalog'")
        if not q.fetchone(): raise ValueError('Sincronización de gastos fijos pendiente')
        q.execute("INSERT INTO n2_state VALUES ('interpretation_mode','paused') ON CONFLICT(key) DO UPDATE SET value='paused'")
        q.execute('SELECT * FROM n2_units WHERE deleted_at IS NULL ORDER BY id');units=q.fetchall()
        q.execute("SELECT * FROM n2_transactions WHERE eligible AND NOT deleted AND fixed_recurrence_id IS NULL AND status IN ('pending','proposed') AND occurred_on BETWEEN %s AND %s AND id>%s ORDER BY id LIMIT 7",(start,end,after))
        selected=q.fetchall();rows=selected[:6];more=len(selected)>6
    # No database lock is held during the external model request.
    proposals,metadata=classify(rows,units)
    with connect() as db,db.cursor() as q:
        q.execute('SELECT pg_advisory_xact_lock(26251103)')
        q.execute('SELECT id,version FROM n2_units WHERE deleted_at IS NULL ORDER BY id')
        if [(u['id'],u['version']) for u in units]!=[(u['id'],u['version']) for u in q.fetchall()]:
            raise ValueError('La matriz cambió durante la interpretación; repite este lote')
        if rows:
            q.execute('SELECT id,version FROM n2_transactions WHERE id=ANY(%s) FOR UPDATE',([t['id'] for t in rows],))
            if {r['id']:r['version'] for r in q.fetchall()}!={r['id']:r['version'] for r in rows}:
                raise ValueError('Los gastos cambiaron durante la interpretación; repite este lote')
        originals={t['id']:t for t in rows}
        for result in proposals:
            tid=result['id'];old=originals[tid]
            q.execute('SELECT unit_id,amount,obligation FROM n2_allocations WHERE transaction_id=%s',(tid,))
            previous=[{**a,'amount':str(a['amount'])} for a in q.fetchall()]
            q.execute('DELETE FROM n2_allocations WHERE transaction_id=%s',(tid,))
            for a in result['allocations']:
                q.execute('INSERT INTO n2_allocations(transaction_id,unit_id,amount,obligation) VALUES (%s,%s,%s,%s)',(tid,a['unit_id'],a['amount'],a['obligation']))
            q.execute('UPDATE n2_transactions SET status=%s,confidence=%s,reason=%s,version=version+1,updated_at=now() WHERE id=%s',(result['status'],result['confidence'],result['reason'],tid))
            q.execute("INSERT INTO n2_corrections(transaction_id,action,before_data,after_data) VALUES (%s,'ai_interpretation',%s,%s)",(tid,Json({'status':old['status'],'reason':old['reason'],'allocations':previous}),Json({**result,**metadata})))
        q.execute("INSERT INTO n2_state VALUES ('last_interpretation_period',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(json.dumps({'start':start.isoformat(),'end':end.isoformat()}),))
    return {'updated':len(proposals),'after':rows[-1]['id'] if rows else after,'has_more':more,'interpretation_paused':True,'model':metadata.get('model'),'start':start.isoformat(),'end':end.isoformat()}
