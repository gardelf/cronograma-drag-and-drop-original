import json
import pytest
from nivel2.ai import classify

def tx():
    return {'id':7,'description':'Partido de pádel con Raúl','movement_type':'withdrawal','source_id':'1','destination_id':'2','eligible':True,'deleted':False,'fixed_recurrence_id':None,'amount':'13.00','currency':'EUR'}

def units():return [{'id':'E05','value_code':'experiencial','name':'Pádel Rivas','description':'Partidos con Raúl y Simone'}]

def response(item):
    class Response:
        status_code=200
        def json(self):return {'status':'completed','id':'resp_test','model':'gpt-5.1','usage':{'total_tokens':100},'output':[{'type':'message','content':[{'type':'output_text','text':json.dumps({'items':[item]})}]}]}
    return Response()

def item():return {'id':7,'unit_id':'E05','value_code':'experiencial','confidence':.85,'reason':'Raúl figura en la descripción personal de los partidos en Rivas','obligation':'discrecional'}

def test_real_api_contract_and_matrix_context(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY','test-only')
    def post(url,**kwargs):
        assert url=='https://api.openai.com/v1/responses'
        p=kwargs['json'];assert p['reasoning']['effort']=='medium' and p['store'] is False
        data=json.loads(p['input'][1]['content'])
        assert 'Raúl y Simone' in data['matrix'][0]['description']
        assert 'source_id' not in data['expenses'][0] and 'raw' not in data['expenses'][0]
        return response(item())
    monkeypatch.setattr('nivel2.ai.requests.post',post)
    proposals,meta=classify([tx()],units())
    assert proposals[0]['status']=='proposed' and proposals[0]['allocations'][0]['unit_id']=='E05'
    assert proposals[0]['allocations'][0]['amount']=='13.00'
    assert meta['response_id']=='resp_test' and 'IA gpt-5.1' in proposals[0]['reason']

@pytest.mark.parametrize('bad',[{'unit_id':'invented'},{'value_code':'creativo'},{'id':999},{'confidence':2}])
def test_invalid_model_results_are_rejected(monkeypatch,bad):
    monkeypatch.setenv('OPENAI_API_KEY','test-only')
    monkeypatch.setattr('nivel2.ai.requests.post',lambda *a,**k:response({**item(),**bad}))
    with pytest.raises(ValueError):classify([tx()],units())

def test_excluded_not_sent_and_errors_do_not_fall_back(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY','test-only')
    def must_not_call(*a,**k):raise AssertionError('Do not send fixed expenses')
    monkeypatch.setattr('nivel2.ai.requests.post',must_not_call)
    t=tx();t['fixed_recurrence_id']='123'
    with pytest.raises(ValueError):classify([t],units())
    r=response(item());r.status_code=401
    monkeypatch.setattr('nivel2.ai.requests.post',lambda *a,**k:r)
    with pytest.raises(ValueError,match='HTTP 401'):classify([tx()],units())
