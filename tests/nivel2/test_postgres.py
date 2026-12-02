"""Integration tests only against a disposable database explicitly marked for tests."""
import os
from datetime import date
import pytest
from nivel2.db import connect, migrate
from nivel2.sync import run_sync
from test_web import client, AUTH

pytestmark=pytest.mark.skipif(os.getenv('NIVEL2_TEST_DATABASE')!='1',reason='Disposable PostgreSQL required')

@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setenv('NIVEL2_HISTORY_START','2025-09-01')
    with connect() as c,c.cursor() as q:
        q.execute('DROP SCHEMA public CASCADE; CREATE SCHEMA public')
    migrate()
    from nivel2.engine import propose
    def fake_ai(rows,units):
        return [dict(propose(t,units),id=t['id']) for t in rows],{'model':'test-mock'}
    monkeypatch.setattr('nivel2.ai_batch.classify',fake_ai)

def group(amount='30.00',description='Comida Maroma',kind='withdrawal',jid='11'):
    return {'id':'1','attributes':{'transactions':[{'transaction_journal_id':jid,'date':'2026-01-15T12:00:00+01:00','description':description,'amount':amount,'currency_code':'EUR','category_name':'Ocio','destination_name':'Cash','source_id':'1','destination_id':'2','type':kind}]}}

class Reader:
    base='https://firefly.example.test'
    def __init__(self,groups):self.groups=groups
    def recurrences(self):return []
    def transactions(self,*args):return self.groups
    def get(self,*args,**kw):return {'data':self.groups[0]} if self.groups else None

def query(sql,params=()):
    with connect() as c,c.cursor() as q:q.execute(sql,params);return q.fetchall()

def post(c,path,data):return c.post('/nivel2/api/'+path,headers={**AUTH,'X-Nivel2-Request':'1'},json=data)

def test_migrations_seed_and_edit_preservation(monkeypatch):
    migrate();assert len(query('SELECT * FROM n2_units'))==20
    assert len(query('SELECT * FROM n2_values'))==5
    assert query("SELECT standard_cost,satisfaction,hours FROM n2_units WHERE id='C01'")[0]==dict(standard_cost=None,satisfaction=None,hours=None)
    c=client(monkeypatch);u=next(u for u in c.get('/nivel2/api/matrix',headers=AUTH).json['units'] if u['id']=='E01')
    u['name']='Trekking editado';assert post(c,'units',u).status_code==200
    migrate();assert query("SELECT name FROM n2_units WHERE id='E01'")[0]['name']=='Trekking editado'
    assert post(c,'units',u).status_code==409
    assert query("SELECT name FROM n2_units WHERE id='R05'")[0]['name']=='Plaza de garaje 39'

def test_idempotency_split_learning_changes_and_deletion(monkeypatch):
    r=Reader([group()]);run_sync(r,True);run_sync(r,True)
    assert len(query('SELECT * FROM n2_transactions'))==1
    t=query('SELECT * FROM n2_transactions')[0];assert t['status']=='proposed'
    c=client(monkeypatch)
    path='transactions/'+str(t['id'])+'/confirm'
    invalid={'version':t['version'],'allocations':[{'unit_id':'H02','amount':'29','obligation':'discrecional'}]}
    assert post(c,path,invalid).status_code==400
    valid={'version':t['version'],'allocations':[{'unit_id':'H02','amount':'20','obligation':'discrecional'},{'unit_id':'C01','amount':'10','obligation':'desconocido'}]}
    assert post(c,path,valid).status_code==200
    assert post(c,path,valid).status_code==409
    summary=c.get('/nivel2/api/summary?start=2026-01-01&end=2026-01-31',headers=AUTH).json
    assert len(summary['items'])==2
    assert sum(float(x['amount']) for x in summary['items'])==30
    run_sync(r,True);assert query('SELECT status FROM n2_transactions')[0]['status']=='confirmed'
    r.groups=[group('35.00')];run_sync(r,True)
    assert query('SELECT status FROM n2_transactions')[0]['status']=='review'
    assert len(query('SELECT * FROM n2_allocations'))==2
    assert not c.get('/nivel2/api/summary?start=2026-01-01&end=2026-01-31',headers=AUTH).json['items']
    r.groups=[];run_sync(r,True);assert query('SELECT deleted FROM n2_transactions')[0]['deleted']
    assert len(query('SELECT * FROM n2_corrections'))==3

def test_confirmed_rule_persists_but_new_journal_needs_confirmation(monkeypatch):
    r=Reader([group()]);run_sync(r,True);t=query('SELECT * FROM n2_transactions')[0];c=client(monkeypatch)
    assert post(c,'transactions/'+str(t['id'])+'/confirm',{'version':t['version'],'allocations':[{'unit_id':'H02','amount':'30.00','obligation':'discrecional'}]}).status_code==200
    r.groups=[group(),group(jid='12')];run_sync(r,True)
    t=query("SELECT * FROM n2_transactions WHERE journal_id='12'")[0]
    assert t['status']=='proposed' and float(t['confidence'])==.95

def test_failed_read_does_not_delete_or_advance_state():
    r=Reader([group()]);run_sync(r,True);before=query('SELECT * FROM n2_state ORDER BY key')
    def fail(*args):raise RuntimeError('HTTP failed')
    r.transactions=fail
    with pytest.raises(RuntimeError):run_sync(r,True)
    assert not query('SELECT deleted FROM n2_transactions')[0]['deleted']
    assert before==query('SELECT * FROM n2_state ORDER BY key')
    assert query('SELECT status,error_code FROM n2_sync_runs ORDER BY id DESC LIMIT 1')[0]=={'status':'error','error_code':'RuntimeError'}

def test_deposit_not_allocated_and_moved_date_not_deleted():
    r=Reader([group(kind='deposit')]);run_sync(r,True)
    assert query('SELECT status FROM n2_transactions')[0]['status']=='excluded'
    assert not query('SELECT * FROM n2_allocations')
    moved=group();moved['attributes']['transactions'][0]['date']='2025-01-01T12:00:00+01:00'
    r.groups=[];r.get=lambda *a,**kw:{'data':moved}
    run_sync(r,True)
    t=query('SELECT * FROM n2_transactions')[0]
    assert not t['deleted'] and t['occurred_on']==date(2025,1,1)

def test_delete_unit_disappears_and_seed_does_not_restore(monkeypatch):
    c=client(monkeypatch)
    unit=next(u for u in c.get('/nivel2/api/matrix',headers=AUTH).json['units'] if u['id']=='E01')
    assert post(c,'units/E01/delete',{'version':0}).status_code==409
    assert post(c,'units/E01/delete',{'version':unit['version']}).status_code==200
    migrate()
    assert 'E01' not in {u['id'] for u in c.get('/nivel2/api/matrix',headers=AUTH).json['units']}
    assert query("SELECT deleted_at FROM n2_units WHERE id='E01'")[0]['deleted_at']
    assert post(c,'units',unit).status_code==409
    assert post(c,'units/E01/delete',{'version':unit['version']}).status_code==200
    assert len(query("SELECT * FROM n2_corrections WHERE action='unit_deleted'"))==1

def test_delete_unit_keeps_confirmed_history_and_stops_proposals(monkeypatch):
    r=Reader([group()]);run_sync(r,True)
    c=client(monkeypatch);t=query('SELECT * FROM n2_transactions')[0]
    assert post(c,'transactions/'+str(t['id'])+'/confirm',{'version':t['version'],'allocations':[{'unit_id':'H02','amount':'30.00','obligation':'discrecional'}]}).status_code==200
    before=c.get('/nivel2/api/summary?start=2026-01-01&end=2026-01-31',headers=AUTH).json
    r.groups=[group(),group(jid='12')];run_sync(r,True)
    proposed=query("SELECT * FROM n2_transactions WHERE journal_id='12'")[0]
    assert post(c,'units/H02/delete',{'version':1}).status_code==200
    assert not query("SELECT * FROM n2_rules WHERE unit_id='H02'")
    assert c.get('/nivel2/api/summary?start=2026-01-01&end=2026-01-31',headers=AUTH).json['items']==before['items']
    historical=query("SELECT * FROM n2_transactions WHERE journal_id='11'")[0]
    assert historical['status']=='confirmed'
    pending=query("SELECT * FROM n2_transactions WHERE journal_id='12'")[0]
    assert pending['status']=='pending' and pending['version']>proposed['version']
    assert not query('SELECT * FROM n2_allocations WHERE transaction_id=%s',(pending['id'],))
    request={'version':proposed['version'],'allocations':[{'unit_id':'H02','amount':'30','obligation':'discrecional'}]}
    assert post(c,'transactions/'+str(pending['id'])+'/confirm',request).status_code==409
    request['version']=pending['version']
    assert post(c,'transactions/'+str(pending['id'])+'/confirm',request).status_code==400
    r.groups.append(group(jid='13'));run_sync(r,True)
    assert query("SELECT status FROM n2_transactions WHERE journal_id='13'")[0]['status']=='proposed'
    assert not query("SELECT a.* FROM n2_allocations a JOIN n2_transactions t ON t.id=a.transaction_id WHERE t.journal_id='13'")
    listing=c.get('/nivel2/api/transactions?start=2026-01-01&end=2026-01-31',headers=AUTH).json
    original=next(t for t in listing['items'] if t['journal_id']=='11')
    assert original['allocations'][0]['unit_deleted'] is True

def test_refresh_existing_pending_without_touching_user_decisions(monkeypatch):
    from nivel2.sync import reinterpret_open
    r=Reader([group(description='psicólogo Oscar')]);run_sync(r,True)
    with connect() as db,db.cursor() as q:
        q.execute("UPDATE n2_transactions SET status='pending',confidence=0,reason='Sin evidencia suficiente'")
        q.execute('DELETE FROM n2_allocations')
        q.execute('SELECT * FROM n2_units WHERE deleted_at IS NULL')
        units=q.fetchall()
        assert reinterpret_open(q,units)==1
        assert reinterpret_open(q,units)==0
    t=query('SELECT * FROM n2_transactions')[0]
    assert t['status']=='proposed'
    c=client(monkeypatch)
    assert post(c,'transactions/'+str(t['id'])+'/confirm',{'version':t['version'],'allocations':[{'unit_id':'R07','amount':'30.00','obligation':'obligado'}]}).status_code==200
    before=query('SELECT * FROM n2_transactions')[0]
    run_sync(r,True)
    assert query('SELECT * FROM n2_transactions')[0]==before

def test_interpreted_tab_omits_unassigned_transactions(monkeypatch):
    r=Reader([group(description='Compra sin explicación')]);run_sync(r,True)
    c=client(monkeypatch);base='/nivel2/api/transactions?start=2026-01-01&end=2026-01-31'
    assert c.get(base+'&status=pending',headers=AUTH).json['total']==1
    assert c.get(base+'&status=interpreted',headers=AUTH).json['total']==1

def test_monthly_exclusion_reset_pause_and_resume(monkeypatch):
    from test_fixed import recurrence
    r=Reader([group(description='ChatGPT'),group(jid='12')])
    r.recurrences=lambda:[recurrence()]
    run_sync(r,True)
    fixed=query("SELECT * FROM n2_transactions WHERE journal_id='11'")[0]
    assert not fixed['eligible'] and fixed['status']=='excluded'
    assert fixed['fixed_recurrence_id']=='1'
    c=client(monkeypatch)
    t=query("SELECT * FROM n2_transactions WHERE journal_id='12'")[0]
    assert post(c,'transactions/'+str(t['id'])+'/confirm',{'version':t['version'],'allocations':[{'unit_id':'H02','amount':'30','obligation':'discrecional'}]}).status_code==200
    assert query('SELECT * FROM n2_rules')
    matrix=c.get('/nivel2/api/matrix',headers=AUTH).json
    assert post(c,'interpretations/reset',{}).status_code==400
    result=post(c,'interpretations/reset',{'confirmation':'REINICIAR INTERPRETACIONES'})
    assert result.status_code==200 and result.json['interpretation_paused']
    assert not query('SELECT * FROM n2_allocations')
    assert not query('SELECT * FROM n2_rules')
    assert not query('SELECT * FROM n2_corrections WHERE transaction_id IS NOT NULL')
    r.groups.append(group(jid='13'))
    run_sync(r,True)
    assert not query('SELECT * FROM n2_allocations')
    assert query("SELECT status FROM n2_transactions WHERE journal_id='12'")[0]['status']=='pending'
    assert c.get('/nivel2/api/matrix',headers=AUTH).json==matrix
    base='/nivel2/api/transactions?start=2026-01-01&end=2026-01-31'
    assert c.get(base+'&status=interpreted',headers=AUTH).json['total']==2
    assert c.get(base+'&status=excluded',headers=AUTH).json['total']==1
    assert post(c,'interpretations/propose',{'start':'2026-01-01','end':'2026-01-31'}).status_code==200
    assert len(query('SELECT * FROM n2_allocations'))==2
    assert not query('SELECT * FROM n2_allocations WHERE transaction_id=%s',(fixed['id'],))

def test_recurrence_failure_preserves_state_and_reset_requires_catalog(monkeypatch):
    c=client(monkeypatch)
    assert post(c,'interpretations/reset',{'confirmation':'REINICIAR INTERPRETACIONES'}).status_code==409
    r=Reader([group()]);run_sync(r,True)
    before=query('SELECT * FROM n2_state ORDER BY key')
    def fail():raise RuntimeError('recurrences failed')
    r.recurrences=fail
    with pytest.raises(RuntimeError):run_sync(r,True)
    assert query('SELECT * FROM n2_state ORDER BY key')==before
    assert query('SELECT status FROM n2_sync_runs ORDER BY id DESC LIMIT 1')[0]['status']=='error'

def test_value_only_proposals_are_visible_without_fabricated_allocations(monkeypatch):
    r=Reader([group(description='Partido pádel Vallina')]);run_sync(r,True)
    c=client(monkeypatch)
    d=c.get('/nivel2/api/transactions?start=2026-01-01&end=2026-01-31&status=interpreted',headers=AUTH).json
    assert d['total']==1 and not d['items'][0]['allocations']
    assert d['items'][0]['status']=='proposed'
    assert not c.get('/nivel2/api/summary?start=2026-01-01&end=2026-01-31',headers=AUTH).json['items']
    u=next(u for u in c.get('/nivel2/api/matrix',headers=AUTH).json['units'] if u['id']=='E01')
    u['description']='Raquetas por Peñalara'
    assert post(c,'units',u).status_code==200
    assert query("SELECT description FROM n2_units WHERE id='E01'")[0]['description']==u['description']

def test_scoped_trial_never_interprets_other_months_or_resumes_worker(monkeypatch):
    november=group(jid='21')
    november['attributes']['transactions'][0]['date']='2026-11-15'
    fixed=group(description='ChatGPT',jid='22')
    fixed['attributes']['transactions'][0]['date']='2026-11-16'
    from test_fixed import recurrence
    r=Reader([group(),november,fixed]);r.recurrences=lambda:[recurrence()]
    run_sync(r,True)
    c=client(monkeypatch)
    assert post(c,'interpretations/reset',{'confirmation':'REINICIAR INTERPRETACIONES'}).status_code==200
    assert post(c,'interpretations/propose',{}).status_code==400
    assert post(c,'interpretations/propose',{'start':'2026-12-01','end':'2026-11-01'}).status_code==400
    result=post(c,'interpretations/propose',{'start':'2026-11-01','end':'2026-11-30'})
    assert result.status_code==200 and result.json['interpretation_paused']
    run_sync(r,True)
    rows={t['journal_id']:t for t in query('SELECT * FROM n2_transactions')}
    assert rows['11']['status']=='pending'
    assert rows['21']['status']=='proposed'
    assert rows['22']['status']=='excluded'
    assert len(query('SELECT * FROM n2_allocations'))==1

def test_initial_view_uses_last_interpreted_period(monkeypatch):
    c=client(monkeypatch)
    assert c.get('/nivel2/api/sync-status',headers=AUTH).json['last_interpretation_period'] is None
    r=Reader([group()]);run_sync(r,True)
    assert c.get('/nivel2/api/sync-status',headers=AUTH).json['last_interpretation_period']=={'start':'2026-01-01','end':'2026-01-31'}
    assert post(c,'interpretations/propose',{'start':'2026-11-01','end':'2026-11-30'}).status_code==200
    assert c.get('/nivel2/api/sync-status',headers=AUTH).json['last_interpretation_period']=={'start':'2026-11-01','end':'2026-11-30'}

def test_ai_batch_preserves_proposals_on_failure_and_orders_unassigned_last(monkeypatch):
    from nivel2.ai_batch import run_batch
    r=Reader([group(description='Compra sin explicación',jid='22'),group(jid='21')]);run_sync(r,True)
    c=client(monkeypatch)
    d=c.get('/nivel2/api/transactions?start=2026-01-01&end=2026-01-31&status=interpreted',headers=AUTH).json
    assert [t['status'] for t in d['items']]==['proposed','pending']
    before=query('SELECT * FROM n2_allocations ORDER BY id')
    def fail(*a):raise ValueError('AI unavailable')
    monkeypatch.setattr('nivel2.ai_batch.classify',fail)
    assert post(c,'interpretations/propose',{'start':'2026-01-01','end':'2026-01-31'}).status_code==400
    assert before==query('SELECT * FROM n2_allocations ORDER BY id')

def test_ai_batches_reject_concurrent_matrix_change(monkeypatch):
    r=Reader([group()]);run_sync(r,True);c=client(monkeypatch)
    before=query('SELECT * FROM n2_allocations')
    def edit_while_calling(rows,units):
        query("UPDATE n2_units SET version=version+1 WHERE id='H02' RETURNING id")
        return [],{}
    monkeypatch.setattr('nivel2.ai_batch.classify',edit_while_calling)
    assert post(c,'interpretations/propose',{'start':'2026-01-01','end':'2026-01-31'}).status_code==400
    assert before==query('SELECT * FROM n2_allocations')

def test_reset_period_preserves_other_months_and_matrix(monkeypatch):
    november=group(jid='21');november['attributes']['transactions'][0]['date']='2026-11-15'
    r=Reader([group(),november]);run_sync(r,True);c=client(monkeypatch)
    before=query("SELECT * FROM n2_allocations WHERE transaction_id=(SELECT id FROM n2_transactions WHERE journal_id='11')")
    matrix=c.get('/nivel2/api/matrix',headers=AUTH).json
    assert post(c,'interpretations/reset-period',{'confirmation':'REINICIAR INTERPRETACIONES','start':'2026-11-01','end':'2026-11-30'}).status_code==200
    assert query("SELECT status FROM n2_transactions WHERE journal_id='21'")[0]['status']=='pending'
    assert before==query("SELECT * FROM n2_allocations WHERE transaction_id=(SELECT id FROM n2_transactions WHERE journal_id='11')")
    assert matrix==c.get('/nivel2/api/matrix',headers=AUTH).json
