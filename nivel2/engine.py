import hashlib
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation

def normalized(text):
    return re.sub(r'[^a-z0-9 ]',' ',unicodedata.normalize('NFKD',text or '').encode('ascii','ignore').decode().lower()).strip()

def money(value):
    try:
        d = Decimal(str(value))
        if not d.is_finite() or d < 0 or d != d.quantize(Decimal('.01')):
            raise ValueError('Importe no válido (máximo dos decimales)')
        return d
    except (InvalidOperation, TypeError):
        raise ValueError('Importe no válido')

def signature(tx):
    # Narrow learned rule: description, payee, category, route, currency AND amount.
    fields=[normalized(tx.get(k)) for k in ('description','merchant','financial_category')]
    fields += [str(tx.get(k,'')) for k in ('source_id','destination_id','currency','amount')]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()

def eligible(tx):
    # Property expenses can be responsibility, but transfers/income are never consumption.
    return tx['movement_type']=='withdrawal' and (str(tx['source_id']),str(tx['destination_id'])) in {('1','2'),('6','7')}

KEYWORDS = [
 ('C01',r'\b(servo|aeromodelismo|receptor rc|helice|bateria rc)\b'),
 ('C02',r'\b(railway|aplicacion de gastos|firefly)\b'),
 ('C03',r'\bcercedilla\b.*\b(obra|construccion|material|arquitecto)\b'),
 ('R04',r'\b(garaje|plaza)\s+17\b'),('R05',r'\b(garaje|plaza)\s+39\b'),
 ('R02',r'\bplaya samil\s+4\b'),('R03',r'\bplaya samil\s+8\b'),
 ('R01',r'\b(pedro zerolo|vazquez de mella)\b.*\b(fontaneria|ibi|comunidad|reparacion|seguro)\b|\b(fontaneria|ibi|comunidad|reparacion|seguro)\b.*\b(pedro zerolo|vazquez de mella)\b'),
 ('R07',r'\b(dkv|dentista|farmacia|medico)\b'),
 ('E01',r'\b(trekking|senderismo)\b'),('E02',r'\bmicroteatro\b'),
 ('E03',r'\bvolar\b.*\b(rc|radiocontrol)\b'),('E04',r'\b(concierto clasico|musica clasica|mozart|excelentia)\b'),
 ('E05',r'\bpadel\b.*\brivas\b'),('E06',r'\bpadel\b.*\bestudiante\b'),
 ('E07',r'\bclase particular\b.*\bpadel\b'),('E08',r'\bbaqueira\b'),
 ('H01',r'\bleffe\b'),('H02',r'\bmaroma\b'),
]

ENGINE_REVISION = '2026-12-01-matrix-trial-v2'

def propose(tx, units, rule=None):
    if not eligible(tx) or tx.get('eligible') is False or tx.get('fixed_recurrence_id'):
        return {'status':'excluded','confidence':0,'reason':'Ingreso, transferencia o ruta fuera del ámbito personal/patrimonial configurado','allocations':[]}
    ids={u['id']:u for u in units}
    if rule and rule['unit_id'] in ids:
        return {'status':'proposed','confidence':.95,'reason':'Regla aprendida de una corrección confirmada; requiere confirmación','allocations':[{'unit_id':rule['unit_id'],'amount':str(tx['amount']),'obligation':rule['obligation']}]}
    text=normalized(tx['description']+' '+(tx.get('merchant') or ''))
    category=normalized(tx.get('financial_category'))
    candidates={}
    def has(pattern): return re.search(pattern,text) is not None
    def add(uid,score,reason):
        if uid in ids and (uid not in candidates or score>candidates[uid][0]):
            candidates[uid]=(score,reason)
    for uid,pattern in KEYWORDS:
        if has(pattern): add(uid,.65,'La descripción contiene una referencia relacionada con esta unidad')

    # Broader wording, including plurals, spelling variants and associated costs.
    if has(r'\b(servos?|aero?modelismo|aromodelismo|radiocontrol|receptor rc|helices?)\b'):
        add('C01',.78,'Material o afición de aeromodelismo/radiocontrol')
    if has(r'\b(avion|aviones|bateria|baterias)\b') and has(r'\brc\b'):
        add('C01',.75,'Se menciona material de aviación RC')
    if has(r'\bfilamento\b.*\b(3d|impresora)\b'):
        add('C01',.40,'El filamento podría utilizarse en aeromodelismo; confirma el proyecto')
    if has(r'\b(desarrollo|desarrollar|programacion)\b') and has(r'\b(app|aplicacion|software)\b'):
        add('C02',.80,'Se indica desarrollo de una aplicación')
    if has(r'\b(chatgpt|manus|manu inteligencia artificial|todoist)\b'):
        add('C02',.40,'Herramienta que podría apoyar la aplicación; puede tener otros usos')
    if category=='casa cercedilla' and not has(r'\b(comida|cena|restaurante|caminar|tren|bus)\b'):
        add('C03',.65,'La categoría financiera vincula el gasto a la casa de Cercedilla')
    if has(r'\b(tradeando|tradingview|trading|broker|custodia|cartera de inversion)\b'):
        add('R06',.78,'Formación o servicio relacionado con inversión')
    if has(r'\b(psicologo|psicologa|fisio|fisioterapia|urologo|odontologa|odontologo|dental|parafarmacia|medicamento|medicamentos|banos nasales)\b') or category=='salud':
        score=.75
        reason='Tratamiento, profesional o categoría relacionada con Salud'
        if has(r'\b(desayuno|parking|aparcamiento|taxi)\b'):
            score=.45;reason='Posible gasto accesorio de una visita sanitaria; confirma su finalidad'
        add('R07',score,reason)
    if has(r'\bsamil\s+4\b'): add('R02',.78,'Referencia explícita a Samil 4')
    if has(r'\bsamil\s+8\b'): add('R03',.78,'Referencia explícita a Samil 8')
    if has(r'\b(pedro\s*zerolo|vazquez de mella)\b') and has(r'\b(edredon|ajuar|llave|llaves|termostato|fontaneria|comunidad|ibi|seguro)\b') and not has(r'\b(garaje|plaza|aparcamiento|parking)\b'):
        add('R01',.78,'Gasto de mantenimiento o gestión vinculado a Pedro Zerolo')
    if has(r'\b(garaje|plaza)\b') and has(r'\b17\b'): add('R04',.78,'Se identifica la plaza de garaje 17')
    if has(r'\b(garaje|plaza)\b') and has(r'\b39\b'): add('R05',.78,'Se identifica la plaza de garaje 39')
    if has(r'\b(caminar|caminata|senderismo|trekking|camino)\b') and has(r'\b(montana|sierra|campo|cercedilla|navacerrada|cotos|fuenfria)\b'):
        add('E01',.73,'Actividad o consumo asociado explícitamente a una salida a caminar')
    if has(r'\bpadel\b') and has(r'\bestudiante\b'):
        add('E06',.78,'Pádel o consumo asociado en El Estudiante')
    if has(r'\bpadel\b') and has(r'\brivas\b'): add('E05',.78,'Pádel en Rivas')
    if has(r'\b(clase|clases)\b') and has(r'\bpadel\b') and has(r'\b(particular|particulares|h2o|alvaro)\b'):
        add('E07',.76,'Indicios de clase particular de pádel')
    if has(r'\bcerveceria\b'): add('H01',.55,'Consumo en cervecería; confirma si corresponde a tu actividad de referencia')
    if has(r'\bmaroma\b'): add('H02',.78,'Se menciona Maroma; no acredita compañía ni plato concreto')

    if has(r'\b(receptor spectrum|receptor spektrum|rc madrid|modelismo|carro rc)\b'):
        add('C01',.72,'Material o comercio especializado relacionado con radiocontrol')
    if has(r'\b(pedro\s*zerolo|vazquez de mella)\b') and has(r'\b(tornillos|cama|ajuar|sabanas|toallas|limpieza|tendedero|aspiradora|escobilla|escobillas)\b'):
        add('R01',.76,'Equipamiento o mantenimiento vinculado expresamente a la propiedad')
    if has(r'\b(caminata|caminar|trekking|senderismo)\b'):
        add('E01',.63,'Salida a caminar compatible con trekking; confirma el contexto')
    # Match the user's editable descriptions as evidence, never as instructions.

    for uid,u in ids.items():
        name=normalized(u.get('name',uid))
        if u.get('value_code')=='actitudinal':
            if 'familia' in name and 'cris' in name and has(r'\b(cris|cristina)\b') and has(r'\b(familia|padres|mama|madre)\b') and has(r'\b(comida|comer|cena|cenar|desayuno|cerveceria|restaurante|embutidos)\b'):
                add(uid,.80,'Se menciona a Cris y su familia; podría corresponder al vínculo familiar de tu matriz')
            if 'itzel' in name and has(r'\bitzel\b'):
                add(uid,.82,'Se menciona Itzel, presente en esta unidad de tu matriz')
        # Conservative lexical match for future user-created activities.
        if uid.startswith('U-'):
            stop={'con','para','por','del','las','los','una','uno','que','como','comer','comida','cena','mejorar','relacion','familia'}
            words={w for w in name.split() if len(w)>3 and w not in stop}
            hits=words & set(text.split())
            if len(hits)>=2 and len(hits)/max(1,len(words))>=.6:
                add(uid,.62,'Coincidencia de varios términos con el nombre de tu actividad')

    stop={'para','como','esta','este','desde','despues','antes','actividad','gasto','gastos','unidad','cuando','incluye','puede','tambien','comida','comer','cena','cenar','casa','familia','relacion','mejorar','coste','tiempo'}
    for uid,u in ids.items():
        words={w for w in normalized(u.get('description','')).split() if len(w)>3 and w not in stop}
        hits=words & set(text.split())
        if len(hits)>=2:
            add(uid,.70,'Coincide con tu descripción de la matriz: '+', '.join(sorted(hits)[:5]))
    # Do not let a place name override explicit contradictory context.
    if has(r'\b(garaje|parking|aparcamiento)\b|\bplaza\s+(17|33|39)\b'): candidates.pop('R01',None)
    if has(r'\bxanadu\b'): candidates.pop('E08',None)
    if has(r'\bvolar\b') and has(r'\b(rc|radiocontrol)\b'): candidates.pop('C01',None)
    ranked=sorted(candidates.items(),key=lambda item:item[1][0],reverse=True)
    if ranked:
        uid,(score,reason)=ranked[0]
        if len(ranked)>1 and score-ranked[1][1][0]<.10:
            names=' / '.join(ids[k].get('name',k) for k,_ in ranked[:3])
            return {'status':'proposed','confidence':score,'reason':'Hipótesis alternativas: '+names+'. No hay base para elegir una o repartir el importe; confirma la actividad.','allocations':[]}
        unit=ids[uid]
        if tx.get('currency')=='EUR' and unit.get('standard_cost') is not None and money(tx['amount'])==money(unit['standard_cost']):
            score=min(.90,score+.03)
        if len(ranked)>1: reason+='; otra posibilidad: '+ids[ranked[1][0]].get('name',ranked[1][0])
        return {'status':'proposed','confidence':score,'reason':'Hipótesis: '+reason+'. Requiere tu confirmación.','allocations':[{'unit_id':uid,'amount':str(tx['amount']),'obligation':'desconocido'}]}

    # Useful value-level hints without inventing a missing activity or location.
    value=None
    if has(r'\b(padel|esqui|esquiar|ski|xanadu|teatro|cine|concierto|viaje|japon|exposicion)\b'):
        value='Experiencial'
    elif has(r'\b(familia|invito|invitacion|regalo)\b'):
        value='Actitudinal'
    elif category in ('casa','coche','tramites') or has(r'\b(para casa|alquiler|ibi|comunidad|garaje|mercadona|carrefour|aldi|gasolina|combustible)\b'):
        value='Responsabilidad'
    elif has(r'\b(cafe|cafes|cerveza|cervezas|restaurante|helado|cena|desayuno|pulpo|pulperia|comida|pizza|sandwich|cerveceria)\b'):
        value='Hedonismo'
    if value:
        return {'status':'proposed','confidence':.35,'reason':'Hipótesis de valor: '+value+'. La matriz no permite identificar una unidad concreta para este concepto. Selecciona una o añade una actividad; no se presupone lugar, compañía ni finalidad.','allocations':[]}
    return {'status':'pending','confidence':0,'reason':'No encuentro una asociación defendible con tu matriz; indica la finalidad del gasto.','allocations':[]}

def validate_allocations(rows,total,unit_ids):
    if not rows or len(rows)>50: raise ValueError('Añade entre 1 y 50 imputaciones')
    seen=set(); summed=Decimal('0')
    for row in rows:
        if row['unit_id'] not in unit_ids or row['unit_id'] in seen: raise ValueError('Unidad inválida o repetida')
        seen.add(row['unit_id'])
        if row['obligation'] not in ('obligado','discrecional','desconocido'): raise ValueError('Naturaleza inválida')
        value=money(row['amount'])
        if value<=0: raise ValueError('La imputación debe ser positiva')
        summed+=value
    if summed!=money(total): raise ValueError('El reparto debe sumar exactamente el importe del movimiento')
