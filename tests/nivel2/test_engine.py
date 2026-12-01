from decimal import Decimal
import pytest
from nivel2.engine import eligible, money, propose, signature, validate_allocations
from nivel2.sync import FireflyReader, normalize

def tx(**kw):
    return dict(dict(movement_type='withdrawal',source_id='1',destination_id='2',description='Comida en Maroma',merchant='Cash',financial_category='Ocio',amount='30.00',currency='EUR'),**kw)

def test_suggestion_is_not_confirmation_and_no_invented_experience():
    result=propose(tx(),[{'id':'H02','standard_cost':30}])
    assert result['status']=='proposed'
    assert result['allocations']==[{'unit_id':'H02','amount':'30.00','obligation':'desconocido'}]
    assert 'hours' not in result and 'satisfaction' not in result

@pytest.mark.parametrize('kind,source,dest',[('deposit','1','2'),('transfer','6','7'),('withdrawal','9','2')])
def test_non_consumption(kind,source,dest):
    assert not eligible(tx(movement_type=kind,source_id=source,destination_id=dest))

@pytest.mark.parametrize('value',[None,'NaN','Infinity','-1','1.001'])
def test_invalid_money(value):
    with pytest.raises(ValueError): money(value)

def test_split_exact_decimal_and_unknown_not_zero():
    rows=[{'unit_id':'C01','amount':'0.10','obligation':'discrecional'},{'unit_id':'C02','amount':'0.20','obligation':'desconocido'}]
    validate_allocations(rows,'0.30',{'C01','C02'})
    with pytest.raises(ValueError): validate_allocations(rows,'0.31',{'C01','C02'})
    with pytest.raises(ValueError): validate_allocations(rows+rows,'0.60',{'C01','C02'})

def test_learned_rule_narrow_and_requires_confirmation():
    t=tx();assert signature(t)!=signature(tx(amount='31.00'))
    assert signature(t)!=signature(tx(source_id='6'))
    r=propose(t,[{'id':'C01'}],{'unit_id':'C01','obligation':'discrecional'})
    assert r['status']=='proposed' and r['confidence']==.95

def test_pagination_and_malformed_response(monkeypatch):
    monkeypatch.setenv('FIREFLY_URL','https://example.test');monkeypatch.setenv('FIREFLY_TOKEN','test')
    reader=FireflyReader();calls=[]
    def get(endpoint,params):
        calls.append(params['page']);return {'data':[{'id':str(params['page'])}],'meta':{'pagination':{'current_page':params['page'],'total_pages':2}}}
    monkeypatch.setattr(reader,'get',get)
    assert len(reader.transactions('2026-01-01','2026-01-31'))==2 and calls==[1,2]
    monkeypatch.setattr(reader,'get',lambda *a:{'data':[]})
    with pytest.raises(ValueError):reader.transactions('2026-01-01','2026-01-31')

def test_stable_journal_required():
    with pytest.raises(ValueError):normalize({'id':'1'},{'date':'2026-01-01'})

@pytest.mark.parametrize('description,uid',[
 ('3 servos analógicos Amazon','C01'),
 ('psicólogo Pedro','R07'),
 ('Clase padel particular h2o','E07'),
 ('Cena el estudiante pádel miércoles','E06'),
 ('Tradeando curso bolsa','R06'),
 ('Manus IA para desarrollo APP','C02'),
 ('comida después de caminar por la montaña con Cris','E01'),
])
def test_broader_hypotheses(description,uid):
    result=propose(tx(description=description),[{'id':uid,'name':uid,'value_code':'creativo','standard_cost':None}])
    assert result['status']=='proposed' and result['allocations'][0]['unit_id']==uid
    assert 'Hipótesis' in result['reason']

def test_ambiguous_spend_is_not_assigned_to_wrong_place_or_property():
    units=[{'id':'E08','name':'Baqueira','standard_cost':'500'},{'id':'R05','name':'Plaza 39'},{'id':'R01','name':'Pedro Zerolo'}]
    for description in ['Esquiar Xanadu','Pedro Zerolo 7 plaza 33','Aparcamiento Pedro Zerolo']:
        r=propose(tx(description=description),units)
        assert not r['allocations']

def test_current_user_created_attitudinal_units():
    units=[{'id':'U-family','name':'Comer con la familia de Cris','value_code':'actitudinal'},
           {'id':'U-itzel','name':'Mejorar la relación con la familia de JA Itzel','value_code':'actitudinal'},
           {'id':'H01','name':'Cervecería','value_code':'hedonismo'}]
    r=propose(tx(description='cervecería con Cris y su mamá'),units)
    assert r['allocations'][0]['unit_id']=='U-family'
    assert propose(tx(description='Desayuno Starbucks Itzel invitación'),units)['allocations'][0]['unit_id']=='U-itzel'
    assert not propose(tx(description='Concierto honky tonk padres Cris'),units)['allocations']

def test_missing_unit_gets_value_hint_not_invented_activity():
    r=propose(tx(description='Piso Juana Doña alquiler'),[])
    assert r['status']=='proposed' and not r['allocations']
    assert 'Responsabilidad' in r['reason']

def test_generic_tools_remain_low_confidence_and_category_alone_is_not_investment():
    units=[{'id':'C02','name':'Aplicación'},{'id':'R06','name':'Cartera'}]
    r=propose(tx(description='ChatGPT'),units)
    assert r['status']=='proposed' and r['confidence']<.5
    assert not propose(tx(description='STARBUCKS COFFEE',financial_category='Inversión'),units)['allocations']

def test_fixed_expenses_never_proposed_and_descriptions_are_used():
    u=[{'id':'U-example','name':'Mi actividad','description':'Excursión con raquetas por Peñalara','value_code':'experiencial'}]
    assert propose(tx(description='Raquetas Peñalara'),u)['allocations'][0]['unit_id']=='U-example'
    assert propose(tx(description='Raquetas Peñalara',eligible=False),u)['status']=='excluded'
    assert propose(tx(description='Raquetas Peñalara',fixed_recurrence_id='5'),u)['status']=='excluded'
    r=propose(tx(description='Partido pádel Vallina'),u)
    assert r['status']=='proposed' and not r['allocations'] and 'Experiencial' in r['reason']
