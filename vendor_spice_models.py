"""Bind a documented local SPICE device model to a QR power-device position."""

from hashlib import sha256
import math
from pathlib import Path
import re
from urllib.parse import urlsplit


_REF = re.compile(r'Q1|D_O[1-6]')
_BANK_REF = re.compile(r'Q[1-4]|D[1-4]|D_IN|D_OUT|D_SN1|D_[OBF][1-6]')
_SYMBOL = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.+-]*')
_DIODE_CARD = re.compile(r'\.model\s+(\S+)\s+D(?=\s|\(|$)', re.IGNORECASE)
_FIELDS = {'path', 'subcircuit', 'pins', 'manufacturer', 'part_number', 'source_url', 'sha256'}
_PARAMETER = re.compile(r'\s*([A-Z][A-Z0-9_]*)\s*=\s*([^,\s()]+)\s*,?', re.IGNORECASE)
_SPICE_NUMBER = re.compile(r'([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)([a-z]*)', re.IGNORECASE)
_UNIT_SCALE = {'':1.,'t':1e12,'g':1e9,'meg':1e6,'k':1e3,'mil':25.4e-6,'m':1e-3,'u':1e-6,
               'n':1e-9,'p':1e-12,'f':1e-15}


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(label+'必须为非空单行文本')
    return value.strip()


def normalize_models(raw=None, *, bank=False):
    """Normalize project data without reading local files."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError('原厂 SPICE 模型必须按 Q1、D_O1…D_O6 保存')
    models = {}
    for ref, item in raw.items():
        if not isinstance(ref, str) or not (_BANK_REF if bank else _REF).fullmatch(ref) or not isinstance(item, dict):
            raise ValueError('无效的原厂 SPICE 器件位号')
        if set(item)-_FIELDS:
            raise ValueError(ref+' 存在未知原厂 SPICE 模型参数')
        entry = {name: _text(item.get(name), f'{ref} {label}') for name, label in (
            ('path','模型文件路径'), ('subcircuit','子电路名称'), ('manufacturer','厂家'),
            ('part_number','料号'), ('source_url','来源链接'))}
        if not _SYMBOL.fullmatch(entry['subcircuit']):
            raise ValueError(ref+' 的 SPICE 子电路名称无效')
        source = urlsplit(entry['source_url'])
        if source.scheme != 'https' or not source.hostname or source.username or source.password or any(c.isspace() for c in entry['source_url']):
            raise ValueError(ref+' 请填写厂家 HTTPS 模型来源链接')
        pins = item.get('pins')
        required_pins = set('DGS' if ref.startswith('Q') else 'AK')
        if not isinstance(pins, (list, tuple)) or not all(isinstance(pin,str) for pin in pins):
            raise ValueError(ref+' 的模型端子必须按 .SUBCKT 声明顺序填写')
        pins = [pin.strip().upper() for pin in pins]
        if len(pins)!=len(required_pins) or set(pins)!=required_pins:
            raise ValueError(ref+' 只支持 '+('D/G/S 三端模型' if ref.startswith('Q') else 'A/K 两端模型'))
        entry['pins'] = pins
        if item.get('sha256'):
            digest = _text(item['sha256'], ref+' 模型 SHA-256').lower()
            if not re.fullmatch('[0-9a-f]{64}', digest):
                raise ValueError(ref+' 模型 SHA-256 格式错误')
            entry['sha256'] = digest
        models[ref] = entry
    return models


def _spice_cards(data):
    if b'\0' in data:
        raise ValueError('请选择可读的 SPICE 文本库；压缩文件请先解包')
    # Latin-1 preserves original bytes of standalone vendor comment text.
    content = data.removeprefix(b'\xef\xbb\xbf').decode('latin1')
    cards = []
    for line in content.splitlines():
        card = line.split(';',1)[0].strip()
        if not card or card.startswith('*'):
            continue
        if card.startswith('+'):
            if not cards:
                raise ValueError('模型文件开头存在无主续行')
            cards[-1] += ' '+card[1:].strip()
        else:
            cards.append(card)
    return cards


def _inspect(data):
    cards = _spice_cards(data)
    names = {}
    subckt_depth = 0
    def declare(name, pins, kind):
        if not _SYMBOL.fullmatch(name) or name.casefold() in names:
            raise ValueError('模型名称无效或重名 '+name)
        names[name.casefold()] = (name,pins,kind)
    for card in cards:
        tokens = card.split()
        directive = tokens[0].lower()
        if directive in ('.inc','.include','.lib','.end','.control','.shell','.exec','.system'):
            raise ValueError('请选择只含模型及其子电路的独立库；不支持依赖文件或仿真控制指令 '+tokens[0])
        if directive=='.subckt':
            if len(tokens)<3:
                raise ValueError('模型文件中的 .SUBCKT 声明无法解析')
            pins = 0
            for token in tokens[2:]:
                if token.lower().startswith('params:') or '=' in token:
                    break
                pins += 1
            if subckt_depth==0:
                declare(tokens[1],pins,'vendor_subcircuit')
            subckt_depth+=1
        elif directive=='.ends':
            subckt_depth-=1
            if subckt_depth<0:
                raise ValueError('模型库有未对应 .SUBCKT 的 .ENDS')
        elif directive=='.model' and subckt_depth==0:
            diode = _DIODE_CARD.match(card)
            if diode:
                declare(diode[1],2,'vendor_diode_card')
    if subckt_depth:
        raise ValueError('模型库有未结束的 .SUBCKT')
    if not names:
        raise ValueError('模型库中没有 .SUBCKT 子电路或 .MODEL 二极管')
    return {name:(pins,kind) for name,pins,kind in names.values()}


def _intrinsic_diode_card(cards, selected, pins):
    """Accept a direct diode card or a wrapper containing only that diode."""
    depth = 0
    name = selected.casefold()
    for index, card in enumerate(cards):
        tokens = card.casefold().split()
        if depth==0:
            diode = _DIODE_CARD.match(card)
            if diode and diode[1].casefold()==name:
                if list(pins)!=['A','K']:
                    raise ValueError('本征二极管固定使用 A、K 端子次序')
                return card
            if tokens[:2]==['.subckt',name]:
                body = cards[index+1:index+4]
                if len(tokens)!=4 or len(body)!=3 or body[-1].lower().split()[0]!='.ends':
                    break
                elements = [line.casefold().split() for line in body[:2] if not line.startswith('.')]
                model_cards = [line for line in body[:2] if _DIODE_CARD.match(line)]
                if len(elements)==1 and len(elements[0])==4 and len(model_cards)==1:
                    element, anode, cathode, model = elements[0]
                    order = dict(zip(pins,tokens[2:]))
                    if (element.startswith('d') and (anode,cathode)==(order.get('A'),order.get('K'))
                            and _DIODE_CARD.match(model_cards[0])[1].casefold()==model):
                        return model_cards[0]
                break
        depth += int(tokens[0]=='.subckt') - int(tokens[0]=='.ends')
    raise ValueError('仅支持本征 .MODEL 二极管或仅含同端口本征二极管的简单封装')


def diode_junction_parameters(data, subcircuit, pins, *, temperature_C=27.):
    """Read nominal-temperature diode charge parameters from frozen vendor bytes.

    Return keyword arguments for DiodeJunction. Unsupported circuitry and
    behavioral, temperature-adjusted, or advanced model cards remain SPICE-only.
    """
    from diode_charge import DiodeJunction

    card = _intrinsic_diode_card(_spice_cards(data),subcircuit,pins)
    fields = card[_DIODE_CARD.match(card).end():].strip()
    if fields.startswith('(') and fields.endswith(')'):
        fields = fields[1:-1].strip()
    values = {}
    end = 0
    for parameter in _PARAMETER.finditer(fields):
        key = parameter[1].upper()
        number = _SPICE_NUMBER.fullmatch(parameter[2])
        if fields[end:parameter.start()].strip() or key in values or not number or number[2].lower() not in _UNIT_SCALE:
            raise ValueError('不支持表达式、未知数值后缀或重复二极管参数 '+key)
        values[key] = float(number[1])*_UNIT_SCALE[number[2].lower()]
        end = parameter.end()
    if fields[end:].strip() or not all(math.isfinite(value) for value in values.values()):
        raise ValueError('未识别完整的有限二极管参数')
    unsupported = values.keys()-{'IS','N','RS','TT','CJO','VJ','M','FC','BV','IBV','NBV',
                                  'TNOM','EG','XTI','ISR','NR','IKF'}
    if unsupported:
        raise ValueError('电荷计算尚未覆盖二极管参数 '+', '.join(sorted(unsupported)))
    if temperature_C!=values.get('TNOM',27.):
        raise ValueError('当前电荷模型只覆盖器件标称温度，尚未覆盖温度修正')
    result = dict(saturation_A=values.get('IS',1e-14),ideality=values.get('N',1.),
                  series_ohm=values.get('RS',0.),transit_s=values.get('TT',0.),
                  junction_F=values.get('CJO',0.),grading=values.get('M',.5),
                  potential_V=values.get('VJ',1.),forward_coefficient=values.get('FC',.5),
                  temperature_C=temperature_C,breakdown_V=values.get('BV'),
                  recombination_A=values.get('ISR',0.),recombination_ideality=values.get('NR',2.),
                  high_injection_A=values.get('IKF'),breakdown_current_A=values.get('IBV'),
                  breakdown_ideality=values.get('NBV',1.))
    DiodeJunction(**result)
    return result


def inspect_subcircuits(path):
    """Return declared subcircuits and diode cards with electrical pin counts."""
    return {name:pins for name,(pins,_) in _inspect(Path(path).expanduser().read_bytes()).items()}


def library_sha256(path):
    return sha256(Path(path).expanduser().read_bytes()).hexdigest()


def prepare_models(raw, count, *, component_items=None, bank=False):
    """Freeze matching library bytes and build stable D/G/S or A/K wrappers."""
    models = normalize_models(raw, bank=bank)
    evidence = {}
    libraries = {}
    known_hashes = {}
    declared = {}
    wrappers = ['* Vendor subcircuits; stable power-device wrapper pin order.']
    for ref, item in sorted(models.items()):
        mos = ref.startswith('Q')
        if not bank and not mos and int(ref[3:])>count:
            raise ValueError(ref+' 原厂模型位号不在当前输出范围')
        bom_ref = 'D1' if not bank and count==1 and ref=='D_O1' else ref
        frozen_part = ((component_items or {}).get(bom_ref) or {}).get('model')
        if frozen_part and frozen_part.strip().casefold()!=item['part_number'].casefold():
            raise ValueError(ref+' 原厂模型料号与器件 BOM 不一致：'+str(frozen_part)+' / '+item['part_number'])
        try:
            data = Path(item['path']).expanduser().read_bytes()
        except OSError as error:
            raise ValueError(ref+' 无法读取已配置的原厂 SPICE 模型文件') from error
        digest = sha256(data).hexdigest()
        if item.get('sha256') and digest!=item['sha256']:
            raise ValueError(ref+' 原厂模型文件内容已变化，请重新导入并核对版本')
        try:
            definitions = _inspect(data)
        except ValueError as error:
            raise ValueError(f'{ref} {error}') from error
        selected = next((key for key in definitions if key.casefold()==item['subcircuit'].casefold()),None)
        if selected is None or definitions[selected][0]!=len(item['pins']):
            raise ValueError(ref+' 的子电路名称或模型声明端子数量与绑定不符')
        source_kind = definitions[selected][1]
        if source_kind=='vendor_diode_card' and item['pins']!=['A','K']:
            raise ValueError(ref+' 的 .MODEL 二极管端子固定为 A、K')
        if digest not in known_hashes:
            for name in definitions:
                key = name.casefold()
                if key in declared or key.startswith(('qr_vendor_', 'bank_vendor_', 'gpwr_','gqr_','gfly_')):
                    raise ValueError(ref+' 模型库子电路重名或占用工具内部名称：'+name)
                declared[key] = ref
            # Use a flat, safe ASCII filename, independent of the source path.
            name = f'Vendor_{ref}_{digest[:12]}.lib'
            libraries[name] = data
            known_hashes[digest] = name
        ports = 'D G S' if mos else 'A K'
        positive = ports[0]
        pins = ' '.join(positive+'_INTERNAL' if pin==positive else pin for pin in item['pins'])
        wrapper = ('BANK_VENDOR_' if bank else 'QR_VENDOR_')+ref
        element = 'DVENDOR' if source_kind=='vendor_diode_card' else 'XVENDOR'
        wrappers.extend((f'.subckt {wrapper} {ports}', f'VPROBE {positive} {positive}_INTERNAL 0',
                         f'{element} {pins} {selected}', f'.ends {wrapper}'))
        evidence[ref] = {k:item[k] for k in ('manufacturer','part_number','source_url','pins')}
        evidence[ref].update(subcircuit=selected,wrapper=wrapper,library_sha256=digest,file=known_hashes[digest],
                             nominal_simulation_temperature_C=27, source_kind=source_kind)
        if not mos:
            try:
                evidence[ref]['junction_parameters'] = diode_junction_parameters(data,selected,item['pins'])
            except ValueError as error:
                evidence[ref]['junction_unavailable'] = str(error)
    if libraries:
        includes = [f'.include {name}' for name in libraries]
        libraries['VendorSwitchDevices.lib'] = ('\n'.join(includes+wrappers)+'\n').encode('ascii')
    return evidence,libraries


def replace_circuit(stage, models):
    for ref, model in models.items():
        terminals = 3 if ref=='Q1' else 2
        pattern = rf'(?m)^(X{ref}(?:\s+\S+){{{terminals}}})[ \t]+GPWR_(?:MOS|DIODE)[^\r\n]*$'
        stage, count = re.subn(pattern, rf'\1 {model["wrapper"]}',stage)
        if count!=1:
            raise ValueError(ref+' 缺少唯一的 QR 功率器件网表卡片')
    return stage


def replace_schematic(content, models, symbol_files):
    """Preserve checked native symbol geometry and order its functional pins."""
    text = content.decode('utf-8')
    replacements = set()
    pattern = re.compile(r'(?ms)^SYMBOL (PowerMos|PowerDiode) ([^\n]+)\n(.*?)(?=^SYMBOL |^TEXT |\Z)')

    def update(match):
        kind, geometry, block = match.groups()
        instance = re.search(r'(?m)^SYMATTR InstName (\S+)$',block)
        if instance is None or instance[1] not in models:
            return match[0]
        ref = instance[1]
        if ref in replacements:
            raise ValueError(ref+' 原生图器件位号重复')
        replacements.add(ref)
        symbol = symbol_files[kind+'.asy'].decode('ascii')
        symbol = re.sub(r'(?m)^SYMATTR ModelFile [^\n]*\n?','',symbol)
        symbol_files['Vendor'+kind+'.asy'] = symbol.encode('ascii')
        block = re.sub(r'(?m)^SYMATTR SpiceLine [^\n]*\n?','',block)
        block = re.sub(r'(?m)^SYMATTR Value [^\n]*$',f'SYMATTR Value {models[ref]["wrapper"]}',block)
        return f'SYMBOL Vendor{kind} {geometry}\n'+block

    text = pattern.sub(update,text)
    if replacements!=set(models):
        raise ValueError('原生图缺少已配置的原厂模型器件 '+', '.join(sorted(set(models)-replacements)))
    text = text.rstrip('\n')+'\nTEXT 64 1840 Left 2 !.include VendorSwitchDevices.lib\n'
    return text.encode('utf-8')
