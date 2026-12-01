"""Read-only recurrence catalogue; exclude actual monthly fixed concepts."""
import re
from difflib import SequenceMatcher
from .engine import normalized, eligible

def monthly_repetition(rep):
    frequency=str(rep.get('type') or '').lower()
    skip=int(rep.get('skip') or 0)
    # Firefly skip counts omitted occurrences: monthly + skip=2 is quarterly.
    return ((frequency in ('monthly','ndom') and skip==0)
            or (frequency=='weekly' and 0<=skip<=3)
            or (frequency=='daily' and 0<=skip<=27))

def key(text):
    text=normalized(text)
    text=re.sub(r'\b(20\d\d|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\b',' ',text)
    return ' '.join(text.split())

def aliases_for(title,description):
    aliases={key(title),key(description)}-{''}
    joined=' '.join(aliases)
    # Observed historical names of the same configured fixed concepts.
    if re.search(r'\b(jazmin|jozmin)\b',joined) and 'limpieza' in joined:
        aliases.update(map(key,['Jozmin Limpieza casa','Limpieza casa Jazmin','Jazmin limpieza','Limpieza Jazmin']))
    if 'icloud' in joined:
        aliases.update(map(key,['Icloud Apple','Icloud + Nube app','Icloud nube apple']))
    if 'spotify' in joined or 'spotyfy' in joined:
        aliases.update(map(key,['Spotify','Spotyfy','Música Spotify']))
    if 'movil' in joined and ('wifi' in joined or 'internet' in joined):
        aliases.update(map(key,['Móvil+internet','Internet movil']))
    for token,variants in {
        'dkv':['Seguro médico DKV'],
        'seguridad social':['Cuota autónomo'],
        'piso juan dona':['Casa alquiler Juana Doña'],
        'agua juana dona':['Agua suministro'],
        'luz juana dona':['Luz'],
        'climatizacion juana dona':['Climatización'],
        'todoist':['todoist a traves de apple bill'],
        'chatgpt':['OPENAI CHATGPT SUBSCR'],
        'ocu':['OCU ORG'],
    }.items():
        if token in joined: aliases.update(map(key,variants))
    return sorted(aliases)

def catalogue(recurrences):
    items=[]
    nonmonthly_ids=[str(r['id']) for r in recurrences if not any(monthly_repetition(rep) for rep in r['attributes'].get('repetitions',[]))]
    for rec in recurrences:
        a=rec['attributes']
        if not a.get('active',False): continue
        reps=a.get('repetitions',[])
        if not any(monthly_repetition(r) for r in reps): continue
        for tx in a.get('transactions',[]):
            kind=tx.get('type') or a.get('type') or 'withdrawal'
            source=str(tx.get('source_id') or '')
            destination=str(tx.get('destination_id') or '')
            if kind!='withdrawal' or (source,destination) not in {('1','2'),('6','7')}: continue
            items.append({'id':str(rec['id']),'title':a.get('title') or tx.get('description') or '',
                          'source_id':source,'destination_id':destination,'currency':tx.get('currency_code'),
                          'nonmonthly_ids':nonmonthly_ids,'aliases':aliases_for(a.get('title'),tx.get('description'))})
    return items

def match_fixed(tx, items):
    if not eligible(tx): return None
    recurrence_id=str((tx.get('raw') or {}).get('recurrence_id') or '')
    if recurrence_id=='0': recurrence_id=''
    description=key(tx.get('description'))
    # Bank merchant references vary each month; normalize only known subscriptions.
    description=re.sub(r'^(spotify|spotyfy) p[a-z0-9]+$',r'\1',description)
    description=re.sub(r'^ocu org \d+$','ocu org',description)
    if recurrence_id and any(recurrence_id in i.get('nonmonthly_ids',[]) for i in items): return None
    for item in items:
        if (str(tx['source_id']),str(tx['destination_id']))!=(item['source_id'],item['destination_id']): continue
        if item.get('currency') and item['currency']!=tx.get('currency'): continue
        if recurrence_id:
            if recurrence_id==item['id']: return item
            # An obsolete monthly recurrence ID can still match the exact current concept.
            if description not in item['aliases']: continue
        for candidate in item['aliases']:
            if description==candidate: return item
            # Never confuse properties / garage numbers or one-off and ordinary fees.
            if set(re.findall(r'\b\d+\b',description))!=set(re.findall(r'\b\d+\b',candidate)): continue
            if bool(re.search(r'\b(ibi|derrama|tasa|extraordinaria)\b',description))!=bool(re.search(r'\b(ibi|derrama|tasa|extraordinaria)\b',candidate)): continue
            left=' '.join(sorted(description.split()));right=' '.join(sorted(candidate.split()))
            if min(len(left),len(right))>=8 and SequenceMatcher(None,left,right).ratio()>=.90:
                return item
    return None

def apply_fixed_exclusions(cur,items):
    cur.execute('SELECT * FROM n2_transactions WHERE NOT deleted ORDER BY id FOR UPDATE')
    for tx in cur.fetchall():
        found=match_fixed(tx,items)
        if found:
            reason='No elegible: gasto fijo recurrente mensual — '+found['title']
            if tx.get('fixed_recurrence_id')==found['id'] and not tx['eligible'] and tx['status']=='excluded' and tx['reason']==reason: continue
            cur.execute("UPDATE n2_transactions SET eligible=false,status='excluded',confidence=0,reason=%s,fixed_recurrence_id=%s,version=version+1 WHERE id=%s",(reason,found['id'],tx['id']))
            cur.execute('DELETE FROM n2_allocations WHERE transaction_id=%s',(tx['id'],))
        elif tx.get('fixed_recurrence_id'):
            base=eligible(tx)
            cur.execute('UPDATE n2_transactions SET fixed_recurrence_id=NULL,eligible=%s,status=%s,confidence=0,reason=%s,version=version+1 WHERE id=%s',
                        (base,'pending' if base else 'excluded','La recurrencia mensual ya no corresponde; revisar elegibilidad',tx['id']))
