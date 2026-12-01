import pytest
from nivel2.fixed import catalogue, match_fixed, monthly_repetition

def recurrence(title='ChatGPT',frequency='monthly',skip=0):
    return {'id':'1','attributes':{'active':True,'title':title,'repetitions':[{'type':frequency,'skip':skip}], 'transactions':[{'description':title,'source_id':'1','destination_id':'2','currency_code':'EUR'}]}}

def tx(description='ChatGPT',**kwargs):
    return dict(description=description,source_id='1',destination_id='2',currency='EUR',movement_type='withdrawal',raw={},**kwargs)

@pytest.mark.parametrize('frequency,skip,expected',[('monthly',0,True),('monthly',2,False),('yearly',0,False),('weekly',0,True),('ndom',0,True),('monthly',1,False)])
def test_frequency(frequency,skip,expected):
    assert monthly_repetition({'type':frequency,'skip':skip}) is expected

def test_route_currency_identity_and_historic_descriptions():
    items=catalogue([recurrence()])
    assert match_fixed(tx('ChatGPT septiembre 2026'),items)
    for field,value in [('source_id','6'),('currency','USD'),('movement_type','deposit')]:
        t=tx();t[field]=value
        assert match_fixed(t,items) is None
    t=tx('Other title');t['raw']={'recurrence_id':'1'}
    assert match_fixed(t,items)
    assert not catalogue([recurrence(frequency='monthly',skip=2)])
    r=recurrence();r['attributes']['active']=False
    assert not catalogue([r])

def test_no_property_number_or_extraordinary_fee_confusion():
    items=catalogue([recurrence('Pedro Zerolo 7 plaza 17')])
    assert match_fixed(tx('Pedro Zerolo 7 plaza 33'),items) is None
    items=catalogue([recurrence('Playa Samil 4 comunidad')])
    assert match_fixed(tx('Playa Samil 4 comunidad derrama'),items) is None
    assert match_fixed(tx('Playa Samil 4 comunidad septiembre 2026'),items)
    assert match_fixed(tx('Jozmin Limpieza casa'),catalogue([recurrence('Limpieza casa Jazmin')]))

def test_zero_recurrence_id_and_known_historic_fixed_names():
    t=tx('Jozmin Limpieza casa');t['raw']={'recurrence_id':'0'}
    assert match_fixed(t,catalogue([recurrence('Jazmin limpieza')]))
    for description,title in [('Seguro médico DKV','Dkv seguro salud'),('Spotify P4763B9CA0','Spotyfy'),('OCU.ORG 0032000002407772','Ocu')]:
        assert match_fixed(tx(description),catalogue([recurrence(title)]))

def test_obsolete_monthly_id_matches_but_known_quarterly_does_not():
    t=tx();t['raw']={'recurrence_id':'2'}
    assert match_fixed(t,catalogue([recurrence()]))
    quarterly=recurrence(skip=2);quarterly['id']='2'
    assert not match_fixed(t,catalogue([recurrence(),quarterly]))
