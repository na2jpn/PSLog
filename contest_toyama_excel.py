"""Fill the two JARL Toyama 50th edition sheets using only the standard library."""
from io import BytesIO
from pathlib import Path
from decimal import Decimal
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from contest_toyama_pdf import BANDS, prepare

TEMPLATE = Path(__file__).parent/'config/templates/pdf/toyama_50.xlsx'
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'


def filled(xml, cells, highlight=None):
    root = ET.fromstring(xml)
    by_ref = {c.get('r'): c for c in root.iter(NS+'c')}
    if highlight:
        # The hidden style row carries the five sides of the entry-band outline.
        row = root.find(f".//{NS}row[@r='{highlight}']")
        for col in 'ABCDE':
            ref = col+str(highlight)
            if ref not in by_ref:
                by_ref[ref] = ET.Element(NS+'c', r=ref)
                row.insert(ord(col)-65, by_ref[ref])
            by_ref[ref].set('s', by_ref[col+'41'].get('s'))
    for ref, value in cells.items():
        if value is None or value == '':
            continue
        cell = by_ref[ref]
        for node in list(cell):
            if node.tag != NS+'f':
                cell.remove(node)
        if isinstance(value, (int, Decimal)):
            cell.set('t','n')
            ET.SubElement(cell,NS+'v').text = str(value)
        else:
            text = str(value)
            if len(text)>32767 or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', text):
                raise ValueError('Excel欄に使用できない文字または長さです: '+ref)
            cell.set('t','inlineStr')
            ET.SubElement(ET.SubElement(cell,NS+'is'),NS+'t').text = text
    return ET.tostring(root, encoding='utf-8')


def workbook(pages):
    data = BytesIO()
    with ZipFile(TEMPLATE) as src, ZipFile(data,'w',ZIP_DEFLATED) as out:
        wb, rel, types = 'xl/workbook.xml','xl/_rels/workbook.xml.rels','[Content_Types].xml'
        catalog, links, content = [ET.fromstring(src.read(k)) for k in (wb,rel,types)]
        sheets = catalog.find(NS+'sheets')
        sheets.clear()
        for parent, key in ((links,'Target'), (content,'PartName')):
            for node in list(parent):
                if '/worksheets/' in node.get(key,''):
                    parent.remove(node)
        for k in src.namelist():
            if k not in (wb,rel,types) and '/worksheets/' not in k:
                out.writestr(k,src.read(k))
        for i,(title,template,cells,highlight) in enumerate(pages,1):
            path = f'xl/worksheets/sheet{i}.xml'
            rid = 'rIdPage'+str(i)
            ET.SubElement(sheets,NS+'sheet',{'name':title,'sheetId':str(i),REL:rid})
            ET.SubElement(links,links[0].tag,Id=rid,Target='/'+path,
                          Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet')
            ET.SubElement(content,content.tag.replace('}Types','}Override'),PartName='/'+path,
                          ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml')
            out.writestr(path,filled(src.read(f'xl/worksheets/sheet{template}.xml'), cells,highlight))
        for k,root in ((wb,catalog),(rel,links),(types,content)):
            out.writestr(k,ET.tostring(root,encoding='utf-8'))
    return data.getvalue()


def render(selection,rule,draft,result,info,context):
    category,values,d,single,edition,all_result = prepare(selection,rule,draft,result,info,context)
    own = selection.rows[0][0]
    pages = []
    groups = {b:sorted((i for i,v in enumerate(values) if v['band']==b),
                       key=lambda i:(values[i]['date'],values[i]['time'])) for b in BANDS}
    def summary(res,reference=False):
        cells = {'G3':int(edition),'H5':'参考 全運用帯域' if reference else category['name'],'H8':own,
                 'B12':len(values),'C12':res.points,'E12':res.multi1,'H12':res.total,
                 'B15':d.get('postcode'),'B16':info['address'],'B17':info.get('tel'),
                 'B18':info['name'],'B19':info['name'] if context.get('station_type')=='club' else '',
                 'B20':info.get('email'),'B21':info.get('licenseclass'),'B22':d['equipment'],
                 'B23':d['antenna'],'B24':str(context['power'])+' W','B25':info['opplace'],
                 'B26':info.get('opcall'),'B27':info.get('multioplist'),'B28':info.get('clubnumber'),
                 'B29':info.get('clubname'),'B30':info.get('comments'),'B35':info['date'],
                 'B36':info['signature'],'B37':info.get('callsign') or own}
        for n,ix in enumerate(groups.values(),3):
            if ix:
                cells['B'+str(n)] = len(ix)
                cells['C'+str(n)] = sum(res.rows[i]['points'] or 0 for i in ix)
                cells['E'+str(n)] = len({res.rows[i]['multi'] for i in ix if res.rows[i]['multi'] is not None})
        red = 3+BANDS.index(category['bands'][0]) if single and not reference else None
        pages.append(('参考 全運用帯域' if reference else 'サマリー',1,cells,red))
    summary(result)
    if single:
        summary(all_result,True)
    for band,ix in groups.items():
        sets = [('ログ',ix)]
        if len(ix)>50:
            sets.append(('重複確認',sorted(ix,key=lambda i:(
                re.split('[0-9]',values[i]['call'].split('/')[0])[-1],values[i]['call']))))
        for title,indices in sets:
            seen = set()
            for start in range(0,len(indices),50):
                page = start//50+1
                part = indices[start:start+50]
                cells = {'G1':rule['year'],'E2':own,'G2':int(band),'K2':page,
                         'E56':len(part),'H56':0,'I56':0}
                if title=='重複確認':
                    cells['B1']='重複確認表'
                for n,i in enumerate(part,6):
                    v,s = values[i],all_result.rows[i]
                    token = s.get('multi')
                    new = token is not None and token not in seen
                    seen.add(token)
                    cells['H56'] += int(new)
                    cells['I56'] += s['points'] or 0
                    row = [int(v['date'][5:7]),int(v['date'][-2:]),v['time'],v['call'],
                           v['rst_sent']+' '+v['sent'],v['rst_received']+' '+v['exchange'],
                           v['area'] if new else '-',s['points'] or 0,v.get('operator_name'),v['mode']]
                    for col,val in zip('BCDEFGHIJK',row):
                        cells[col+str(n)] = val
                pages.append((f'{title} {band}MHz-{page}',2,cells,None))
    return workbook(pages)
