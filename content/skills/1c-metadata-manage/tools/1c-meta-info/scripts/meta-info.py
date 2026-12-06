# meta-info v1.4 — Compact summary of 1C metadata object (Python port)
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
import argparse
import os
import re
import sys

from lxml import etree

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

# ── arg parsing ──────────────────────────────────────────────

parser = argparse.ArgumentParser(allow_abbrev=False)
parser.add_argument("-ObjectPath", "-Path", required=True)
parser.add_argument("-Mode", choices=["overview", "brief", "full"], default="overview")
parser.add_argument("-Name", default="")
parser.add_argument("-Limit", type=int, default=150)
parser.add_argument("-Offset", type=int, default=0)
parser.add_argument("-OutFile", default="")
args = parser.parse_args()

object_path = args.ObjectPath
mode = args.Mode
drill_name = args.Name
limit = args.Limit
offset = args.Offset
out_file = args.OutFile

# ── output helper ────────────────────────────────────────────
lines = []


def out(text):
    lines.append(text)


# ── resolve path ─────────────────────────────────────────────

if not os.path.isabs(object_path):
    object_path = os.path.join(os.getcwd(), object_path)

if os.path.isdir(object_path):
    dir_name = os.path.basename(object_path)
    candidate = os.path.join(object_path, f"{dir_name}.xml")
    sibling = os.path.join(os.path.dirname(object_path), f"{dir_name}.xml")
    if os.path.exists(candidate):
        object_path = candidate
    elif os.path.exists(sibling):
        object_path = sibling
    else:
        xml_files = [f for f in os.listdir(object_path) if f.endswith(".xml")]
        if xml_files:
            object_path = os.path.join(object_path, xml_files[0])
        else:
            print(f"[ERROR] No XML file found in directory: {object_path}")
            sys.exit(1)

if not os.path.exists(object_path):
    file_name = os.path.splitext(os.path.basename(object_path))[0]
    parent_dir = os.path.dirname(object_path)
    parent_dir_name = os.path.basename(parent_dir)
    if file_name == parent_dir_name:
        candidate = os.path.join(os.path.dirname(parent_dir), f"{file_name}.xml")
        if os.path.exists(candidate):
            object_path = candidate

if not os.path.exists(object_path):
    print(f"[ERROR] File not found: {object_path}")
    sys.exit(1)

# ── Load XML ─────────────────────────────────────────────────

NS = {
    "md":  "http://v8.1c.ru/8.3/MDClasses",
    "v8":  "http://v8.1c.ru/8.1/data/core",
    "xr":  "http://v8.1c.ru/8.3/xcf/readable",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
    "xs":  "http://www.w3.org/2001/XMLSchema",
    "cfg": "http://v8.1c.ru/8.1/data/enterprise/current-config",
    "app": "http://v8.1c.ru/8.2/managed-application/core",
}

XSI_NS = NS["xsi"]

parser_xml = etree.XMLParser(remove_blank_text=False)
tree = etree.parse(object_path, parser_xml)
xml_root = tree.getroot()


def local_name(node):
    return etree.QName(node.tag).localname


def find(parent, xpath):
    if parent is None:
        return None
    r = parent.xpath(xpath, namespaces=NS)
    return r[0] if r else None


def find_all(parent, xpath):
    if parent is None:
        return []
    return parent.xpath(xpath, namespaces=NS)


def inner_text(node):
    if node is None:
        return ""
    return node.text or ""


def text_of(node):
    if node is None:
        return ""
    return (node.text or "").strip()


md_root = find(xml_root, "/md:MetaDataObject") if local_name(xml_root) != "MetaDataObject" else xml_root
if local_name(xml_root) == "MetaDataObject":
    md_root = xml_root
else:
    print("[ERROR] Not a valid 1C metadata XML file")
    sys.exit(1)

# ── Detect object type ───────────────────────────────────────

type_node = None
md_type = ""
for child in md_root:
    if not isinstance(child.tag, str):
        continue
    if etree.QName(child.tag).namespace == "http://v8.1c.ru/8.3/MDClasses":
        type_node = child
        md_type = local_name(child)
        break

if type_node is None:
    print("[ERROR] Cannot detect metadata type")
    sys.exit(1)

# ── Type name maps ───────────────────────────────────────────

type_name_map = {
    "Catalog": "Справочник", "Document": "Документ", "Enum": "Перечисление",
    "Constant": "Константа", "InformationRegister": "Регистр сведений",
    "AccumulationRegister": "Регистр накопления", "AccountingRegister": "Регистр бухгалтерии",
    "CalculationRegister": "Регистр расчёта", "ChartOfAccounts": "План счетов",
    "ChartOfCharacteristicTypes": "План видов характеристик",
    "ChartOfCalculationTypes": "План видов расчёта", "BusinessProcess": "Бизнес-процесс",
    "Task": "Задача", "ExchangePlan": "План обмена", "DocumentJournal": "Журнал документов",
    "Report": "Отчёт", "DataProcessor": "Обработка",
    "DefinedType": "Определяемый тип", "CommonModule": "Общий модуль",
    "ScheduledJob": "Регламентное задание", "EventSubscription": "Подписка на событие",
    "HTTPService": "HTTP-сервис", "WebService": "Веб-сервис",
    "ExternalDataSource": "Внешний источник данных", "Table": "Таблица внешнего источника",
}

ref_type_map = {
    "CatalogRef": "СправочникСсылка", "DocumentRef": "ДокументСсылка",
    "EnumRef": "ПеречислениеСсылка", "ChartOfAccountsRef": "ПланСчетовСсылка",
    "ChartOfCharacteristicTypesRef": "ПВХСсылка", "ChartOfCalculationTypesRef": "ПВРСсылка",
    "ExchangePlanRef": "ПланОбменаСсылка", "BusinessProcessRef": "БизнесПроцессСсылка",
    "TaskRef": "ЗадачаСсылка",
    "ExternalDataSourceTableRef": "ВнешнийИсточникДанныхТаблицаСсылка",
}

reg_type_map = {
    "AccumulationRegister": "РН", "AccountingRegister": "РБ",
    "CalculationRegister": "РР", "InformationRegister": "РС",
}

period_map = {
    "Nonperiodical": "Непериодический", "Day": "День", "Month": "Месяц",
    "Quarter": "Квартал", "Year": "Год", "Second": "Секунда",
}

write_mode_map = {
    "Independent": "независимая", "RecorderSubordinate": "подчинение регистратору",
}

reuse_map = {
    "DontUse": "нет", "DuringRequest": "на время вызова", "DuringSession": "на время сеанса",
}

event_map = {
    "BeforeWrite": "ПередЗаписью", "OnWrite": "ПриЗаписи", "AfterWrite": "ПослеЗаписи",
    "BeforeDelete": "ПередУдалением", "Posting": "ОбработкаПроведения",
    "UndoPosting": "ОбработкаУдаленияПроведения",
    "OnReadAtServer": "ПриЧтенииНаСервере",
    "FillCheckProcessing": "ОбработкаПроверкиЗаполнения",
}

object_type_map = {
    "CatalogObject": "СправочникОбъект", "DocumentObject": "ДокументОбъект",
    "ChartOfAccountsObject": "ПланСчетовОбъект",
    "ChartOfCharacteristicTypesObject": "ПВХОбъект",
    "BusinessProcessObject": "БизнесПроцессОбъект", "TaskObject": "ЗадачаОбъект",
    "ExchangePlanObject": "ПланОбменаОбъект",
    "InformationRegisterRecordSet": "НаборЗаписейРС",
    "AccumulationRegisterRecordSet": "НаборЗаписейРН",
    "AccountingRegisterRecordSet": "НаборЗаписейРБ",
    "ChartOfCalculationTypesObject": "ПВРОбъект",
    "CalculationRegisterRecordSet": "НаборЗаписейРР",
    "SequenceRecordSet": "НаборЗаписейПоследовательности",
    "RecalculationRecordSet": "НаборЗаписейПерерасчета",
    "CatalogManager": "СправочникМенеджер", "DocumentManager": "ДокументМенеджер",
    "DocumentJournalManager": "ЖурналДокументовМенеджер",
    "EnumManager": "ПеречислениеМенеджер",
    "ConstantValueManager": "КонстантаМенеджерЗначения",
    "InformationRegisterManager": "РегистрСведенийМенеджер",
    "AccumulationRegisterManager": "РегистрНакопленияМенеджер",
    "AccountingRegisterManager": "РегистрБухгалтерииМенеджер",
    "CalculationRegisterManager": "РегистрРасчетаМенеджер",
    "ChartOfAccountsManager": "ПланСчетовМенеджер",
    "ChartOfCharacteristicTypesManager": "ПВХМенеджер",
    "ChartOfCalculationTypesManager": "ПВРМенеджер",
    "ExchangePlanManager": "ПланОбменаМенеджер",
    "BusinessProcessManager": "БизнесПроцессМенеджер",
    "TaskManager": "ЗадачаМенеджер",
    "DataProcessorManager": "ОбработкаМенеджер", "ReportManager": "ОтчетМенеджер",
}

number_period_map = {
    "Year": "по году", "Quarter": "по кварталу", "Month": "по месяцу", "Day": "по дню",
    "WholeCatalog": "сквозная",
}

ru_type_name = type_name_map.get(md_type, md_type)

# ── Helpers ──────────────────────────────────────────────────


def get_ml_text(node):
    if node is None:
        return ""
    c = find(node, "v8:item[v8:lang='ru']/v8:content")
    if c is not None:
        return inner_text(c)
    c = find(node, "v8:item/v8:content")
    if c is not None:
        return inner_text(c)
    t = text_of(node)
    if t:
        return t
    return ""


def format_type(type_node_el):
    if type_node_el is None:
        return ""
    types = []
    for t in find_all(type_node_el, "v8:Type"):
        types.append(format_single_type(inner_text(t), type_node_el))
    for t in find_all(type_node_el, "v8:TypeSet"):
        types.append(format_single_type_set(inner_text(t)))
    if len(types) == 0:
        return ""
    if len(types) == 1:
        return types[0]
    return " | ".join(types)


def format_single_type(raw, parent_node):
    if raw == "xs:string":
        # Parameters are always explicit: without qualifiers the platform reads an
        # unlimited string, and a bare "Строка" would hide that.
        sq = find(parent_node, "v8:StringQualifiers/v8:Length")
        al = find(parent_node, "v8:StringQualifiers/v8:AllowedLength")
        length = inner_text(sq) if sq is not None else "0"
        if al is not None and inner_text(al) == "Fixed":
            return f"Строка({length},fixed)"
        return f"Строка({length})"
    if raw == "xs:decimal":
        # Without qualifiers the platform reads a number as 0,0 — always explicit.
        dg = find(parent_node, "v8:NumberQualifiers/v8:Digits")
        fr = find(parent_node, "v8:NumberQualifiers/v8:FractionDigits")
        sg = find(parent_node, "v8:NumberQualifiers/v8:AllowedSign")
        d = inner_text(dg) if dg is not None else "0"
        f = inner_text(fr) if fr is not None else "0"
        if sg is not None and inner_text(sg) == "Nonnegative":
            return f"Число({d},{f},nonneg)"
        return f"Число({d},{f})"
    if raw == "xs:boolean":
        return "Булево"
    if raw == "xs:dateTime":
        dq = find(parent_node, "v8:DateQualifiers/v8:DateFractions")
        if dq is not None:
            dv = inner_text(dq)
            if dv == "Date":
                return "Дата"
            if dv == "Time":
                return "Время"
            if dv == "DateTime":
                return "ДатаВремя"
            return "Дата"
        return "ДатаВремя"
    if raw == "v8:ValueStorage":
        return "ХранилищеЗначения"
    if raw == "v8:UUID":
        return "УникальныйИдентификатор"
    if raw == "xs:base64Binary":
        # Always BinaryData, even without qualifiers: measured on 8.3.24.1691 — the
        # platform loads and dumps such a node as unlimited binary data.
        return "ДвоичныеДанные"
    if raw == "v8:Null":
        return "Null"
    # Normalize d5p1:/dNpN: → cfg: (both map to same namespace)
    raw = re.sub(r'^d\d+p\d+:', 'cfg:', raw)
    # cfg:CatalogRef.Xxx -> СправочникСсылка.Xxx
    m = re.match(r'^cfg:(\w+)Ref\.(.+)$', raw)
    if m:
        prefix = f"{m.group(1)}Ref"
        objn = m.group(2)
        if prefix in ref_type_map:
            return f"{ref_type_map[prefix]}.{objn}"
    # cfg:EnumRef.Xxx
    m = re.match(r'^cfg:EnumRef\.(.+)$', raw)
    if m:
        return f"ПеречислениеСсылка.{m.group(1)}"
    # cfg:Characteristic.Xxx
    m = re.match(r'^cfg:Characteristic\.(.+)$', raw)
    if m:
        return f"Характеристика.{m.group(1)}"
    # cfg:DefinedType.Xxx
    m = re.match(r'^cfg:DefinedType\.(.+)$', raw)
    if m:
        return f"ОпределяемыйТип.{m.group(1)}"
    # Object types (DocumentObject.X / InformationRegisterRecordSet.X …) — a known
    # map, otherwise they printed in English while the same types printed in Russian
    # in subscription sources.
    m = re.match(r'^cfg:(\w+)\.(.+)$', raw)
    if m and m.group(1) in object_type_map:
        return f"{object_type_map[m.group(1)]}.{m.group(2)}"
    # Strip cfg: prefix
    m = re.match(r'^cfg:(.+)$', raw)
    if m:
        return m.group(1)
    return raw


def format_flags(a_props, is_dimension=False):
    flags = []
    fc = find(a_props, "md:FillChecking")
    if fc is not None and inner_text(fc) == "ShowError":
        flags.append("обязательный")
    idx = find(a_props, "md:Indexing")
    if idx is not None:
        iv = inner_text(idx)
        if iv == "Index":
            flags.append("индекс")
        elif iv == "IndexWithAdditionalOrder":
            flags.append("индекс+доп")
    if is_dimension:
        master = find(a_props, "md:Master")
        if master is not None and inner_text(master) == "true":
            flags.append("ведущее")
    ml = find(a_props, "md:MultiLine")
    if ml is not None and inner_text(ml) == "true":
        flags.append("многострочный")
    use = find(a_props, "md:Use")
    if use is not None:
        uv = inner_text(use)
        if uv == "ForFolder":
            flags.append("для папок")
        elif uv == "ForFolderAndItem":
            flags.append("для папок и элементов")
    if not flags:
        return ""
    return f"  [{', '.join(flags)}]"


def get_attributes(parent_node, child_tag="Attribute", is_dimension=False):
    result = []
    for attr in find_all(parent_node, f"md:{child_tag}"):
        aprops = find(attr, "md:Properties")
        if aprops is None:
            continue
        attr_name = inner_text(find(aprops, "md:Name"))
        type_str = format_type(find(aprops, "md:Type"))
        aflags = format_flags(aprops, is_dimension)
        result.append({"Name": attr_name, "Type": type_str, "Flags": aflags, "Props": aprops})
    return result


def get_tabular_sections(parent_node):
    result = []
    for ts in find_all(parent_node, "md:TabularSection"):
        tprops = find(ts, "md:Properties")
        ts_name = inner_text(find(tprops, "md:Name"))
        tchild_objs = find(ts, "md:ChildObjects")
        cols = get_attributes(tchild_objs) if tchild_objs is not None else []
        result.append({"Name": ts_name, "Columns": cols, "ColCount": len(cols)})
    return result


def format_attr_line(attr, max_name_len=30):
    padded = attr["Name"].ljust(max_name_len)
    return f"  {padded} {attr['Type']}{attr['Flags']}"


def get_max_name_len(attrs):
    mx = 10
    for a in attrs:
        if len(a["Name"]) > mx:
            mx = len(a["Name"])
    return min(mx + 2, 40)


def get_simple_children(parent_node, tag):
    result = []
    for child in find_all(parent_node, f"md:{tag}"):
        result.append(inner_text(child))
    return result


def sort_attrs_ref_first(attrs):
    refs = []
    prims = []
    for a in attrs:
        t = a["Type"]
        if (re.search(r'Ссылка\.', t) or re.search(r'Характеристика\.', t) or
                re.search(r'ОпределяемыйТип\.', t) or re.search(r'ПланСчетовСсылка', t) or
                re.search(r'ПВХСсылка', t) or re.search(r'ПВРСсылка', t)):
            refs.append(a)
        else:
            prims.append(a)
    return refs + prims


def decline_cols(n):
    m = n % 10
    h = n % 100
    if 11 <= h <= 19:
        return "колонок"
    if m == 1:
        return "колонка"
    if 2 <= m <= 4:
        return "колонки"
    return "колонок"


def format_source_type(raw):
    raw = re.sub(r'^d\d+p\d+:', 'cfg:', raw)
    m = re.match(r'^cfg:(\w+)\.(.+)$', raw)
    if m:
        prefix = m.group(1)
        name = m.group(2)
        if prefix in object_type_map:
            return f"{object_type_map[prefix]}.{name}"
    # A bare kind without a dot can be a source too: meta-compile writes a manager
    # (ДокументМенеджер) as a plain v8:Type; no "(все)" suffix — it is the manager
    # type itself, not the class of objects.
    m = re.match(r'^cfg:(\w+)$', raw)
    if m and m.group(1) in object_type_map:
        return object_type_map[m.group(1)]
    m = re.match(r'^cfg:(.+)$', raw)
    if m:
        return m.group(1)
    return raw


# ── Config root, defined types, type-set glossary ───────────

_type_set_glossary = {}
_defined_type_cache = {}
_config_root_probed = False
_config_root_dir = None
_in_type_set_expansion = False
_composed_type_threshold = 5
_collapsed_names = []


def find_config_root_dir():
    d = os.path.dirname(object_path)
    for _ in range(8):
        if not d:
            break
        if (os.path.isfile(os.path.join(d, "Ext", "ParentConfigurations.bin"))
                or os.path.isfile(os.path.join(d, "Configuration.xml"))):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def get_config_root_dir():
    global _config_root_probed, _config_root_dir
    if not _config_root_probed:
        _config_root_probed = True
        _config_root_dir = find_config_root_dir()
    return _config_root_dir


def resolve_defined_type(dt_name):
    if dt_name in _defined_type_cache:
        return _defined_type_cache[dt_name]
    global _in_type_set_expansion
    res = {"Found": False, "Broken": False, "Members": []}
    root = get_config_root_dir()
    if root:
        dt_path = os.path.join(root, "DefinedTypes", f"{dt_name}.xml")
        if os.path.isfile(dt_path):
            try:
                dt_tree = etree.parse(dt_path)
                tn = dt_tree.getroot().find(f"{{{NS['md']}}}DefinedType/{{{NS['md']}}}Properties/{{{NS['md']}}}Type")
                if tn is not None:
                    members = []
                    _in_type_set_expansion = True
                    try:
                        for c in tn:
                            if not isinstance(c.tag, str):
                                continue
                            local = etree.QName(c.tag).localname
                            if local == "Type":
                                members.append(format_single_type(c.text or "", tn))
                            elif local == "TypeSet":
                                members.append(format_single_type_set(c.text or ""))
                    finally:
                        _in_type_set_expansion = False
                    res["Members"] = members
                    res["Found"] = True
            except Exception:
                res["Broken"] = True
            if not res["Found"]:
                res["Broken"] = True
    _defined_type_cache[dt_name] = res
    return res


def register_type_set(label, kind, name):
    if _in_type_set_expansion:
        return
    if label in _type_set_glossary:
        return
    _type_set_glossary[label] = {"Kind": kind, "Name": name}


def format_single_type_set(raw):
    raw = re.sub(r'^d\d+p\d+:', 'cfg:', raw)
    m = re.match(r'^cfg:DefinedType\.(.+)$', raw)
    if m:
        label = f"ОпределяемыйТип.{m.group(1)}"
        register_type_set(label, "DefinedType", m.group(1))
        return label
    m = re.match(r'^cfg:Characteristic\.(.+)$', raw)
    if m:
        label = f"Характеристика.{m.group(1)}"
        register_type_set(label, "Characteristic", m.group(1))
        return label
    if raw == "cfg:AnyRef":
        return "ЛюбаяСсылка"
    if raw == "cfg:AnyIBRef":
        return "ЛюбаяСсылкаИБ"
    m = re.match(r'^cfg:(\w+Ref)$', raw)
    if m and m.group(1) in ref_type_map:
        return f"{ref_type_map[m.group(1)]} (все)"
    m = re.match(r'^cfg:(\w+)$', raw)
    if m and m.group(1) in object_type_map:
        return f"{object_type_map[m.group(1)]} (все)"
    m = re.match(r'^cfg:(.+)$', raw)
    if m:
        return m.group(1)
    return raw


def get_type_set_glossary_lines():
    lines = []
    for label, entry in _type_set_glossary.items():
        if entry["Kind"] == "Characteristic":
            lines.append(f"  {label} — набор определяется данными ПВХ")
            continue
        dt = resolve_defined_type(entry["Name"])
        if not dt["Found"]:
            lines.append(f"  {label} — " + ("файл типа не разобран" if dt["Broken"]
                                             else "файла типа нет в выгрузке"))
            continue
        members = list(dt["Members"])
        if not members:
            lines.append(f"  {label} — состав пуст")
        elif len(members) <= _composed_type_threshold:
            lines.append(f"  {label} → {' | '.join(members)}")
        else:
            lines.append(f"  {label} — типов: {len(members)}")
            lines.append(f"    раскрыть: meta-info -ObjectPath DefinedTypes/{entry['Name']}.xml -Mode full")
    return lines


def format_md_object_ref(raw):
    if not raw:
        return ""
    m = re.match(r'^(\w+)\.(.+)$', raw)
    if m:
        key = f"{m.group(1)}Ref"
        if key in ref_type_map:
            return f"{ref_type_map[key]}.{m.group(2)}"
    return raw


# ── Standard attributes ──────────────────────────────────────

_std_attr_required_default = {
    "Catalog": {"Owner": True, "Description": True},
    "Document": {"Date": True},
    "ExchangePlan": {"Description": True, "Code": True},
    "ChartOfAccounts": {"Description": True, "Code": True},
    "ChartOfCharacteristicTypes": {"Description": True},
    "ChartOfCalculationTypes": {"Description": True},
}


def test_std_attr_required(props_node, attr_name, obj_type):
    fc = find(props_node, f"md:StandardAttributes/xr:StandardAttribute[@name='{attr_name}']/xr:FillChecking")
    if fc is not None:
        return inner_text(fc) == "ShowError"
    return _std_attr_required_default.get(obj_type, {}).get(attr_name, False)


def new_std_attr(name, type_str, flags):
    f = [x for x in (flags or []) if x]
    flag_str = f"  [{', '.join(f)}]" if f else ""
    return {"Name": name, "Type": type_str, "Flags": flag_str}


def get_standard_attributes(props_node, obj_type, mode):
    result = []
    if props_node is None:
        return result
    if obj_type == "Catalog":
        owners = []
        for it in find_all(props_node, "md:Owners/xr:Item"):
            owners.append(format_md_object_ref(inner_text(it)))
        if owners:
            req = "обязательный" if test_std_attr_required(props_node, "Owner", obj_type) else None
            result.append(new_std_attr("Владелец", ", ".join(owners), [req]))
    if obj_type == "ChartOfCharacteristicTypes":
        vt = find(props_node, "md:Type")
        if vt is not None:
            cnt = len(find_all(vt, "v8:Type")) + len(find_all(vt, "v8:TypeSet"))
            if cnt > _composed_type_threshold:
                _collapsed_names.append("ТипЗначения")
                type_str = f"Составной ({cnt})"
            else:
                type_str = format_type(vt)
            if type_str:
                result.append(new_std_attr("ТипЗначения", type_str, []))
    if obj_type in ("Document", "BusinessProcess", "Task"):
        req = "обязательный" if test_std_attr_required(props_node, "Date", obj_type) else None
        result.append(new_std_attr("Дата", "Дата", [req]))
    if obj_type in ("Document", "BusinessProcess", "Task"):
        num_len = find(props_node, "md:NumberLength")
        if num_len is not None and inner_text(num_len).isdigit() and int(inner_text(num_len)) > 0:
            num_type = find(props_node, "md:NumberType")
            nt = "Число" if num_type is not None and inner_text(num_type) == "Number" else "Строка"
            flags = []
            if test_std_attr_required(props_node, "Number", obj_type):
                flags.append("обязательный")
            num_per = find(props_node, "md:NumberPeriodicity")
            if num_per is not None and inner_text(num_per) in number_period_map:
                flags.append(number_period_map[inner_text(num_per)])
            allowed = find(props_node, "md:NumberAllowedLength")
            if allowed is not None and inner_text(allowed) == "Fixed":
                flags.append("фикс. длина")
            auto = find(props_node, "md:Autonumbering")
            if auto is not None and inner_text(auto) == "true":
                flags.append("авто")
            result.append(new_std_attr("Номер", f"{nt}({inner_text(num_len)})", flags))
    code_len = find(props_node, "md:CodeLength")
    if code_len is not None and inner_text(code_len).isdigit() and int(inner_text(code_len)) > 0:
        code_type = find(props_node, "md:CodeType")
        ct = "Число" if code_type is not None and inner_text(code_type) == "Number" else "Строка"
        flags = []
        if test_std_attr_required(props_node, "Code", obj_type):
            flags.append("обязательный")
        allowed = find(props_node, "md:CodeAllowedLength")
        if allowed is not None and inner_text(allowed) == "Fixed":
            flags.append("фикс. длина")
        result.append(new_std_attr("Код", f"{ct}({inner_text(code_len)})", flags))
    desc_len = find(props_node, "md:DescriptionLength")
    if desc_len is not None and inner_text(desc_len).isdigit() and int(inner_text(desc_len)) > 0:
        req = "обязательный" if test_std_attr_required(props_node, "Description", obj_type) else None
        result.append(new_std_attr("Наименование", f"Строка({inner_text(desc_len)})", [req]))
    return result


def get_standard_attributes_full(props_node, obj_type, obj_name):
    self_ref = {
        "Catalog": "СправочникСсылка", "ChartOfCharacteristicTypes": "ПВХСсылка",
        "ChartOfAccounts": "ПланСчетовСсылка", "ChartOfCalculationTypes": "ПВРСсылка",
        "ExchangePlan": "ПланОбменаСсылка", "Document": "ДокументСсылка",
        "BusinessProcess": "БизнесПроцессСсылка", "Task": "ЗадачаСсылка",
    }.get(obj_type, "")
    if self_ref:
        self_ref = f"{self_ref}.{obj_name}"
    result = []
    if self_ref:
        result.append(new_std_attr("Ссылка", self_ref, []))
    result.append(new_std_attr("ПометкаУдаления", "Булево", []))
    hier = find(props_node, "md:Hierarchical")
    is_hier = (hier is not None and inner_text(hier) == "true") or obj_type == "ChartOfAccounts"
    if is_hier and self_ref:
        result.append(new_std_attr("Родитель", self_ref, []))
        ht = find(props_node, "md:HierarchyType")
        if obj_type == "Catalog" and (ht is None or inner_text(ht) == "HierarchyFoldersAndItems"):
            result.append(new_std_attr("ЭтоГруппа", "Булево", []))
    if obj_type == "Document":
        result.append(new_std_attr("Проведен", "Булево", []))
    if obj_type == "ExchangePlan":
        result += [new_std_attr("ЭтотУзел", "Булево", []),
                   new_std_attr("НомерОтправленного", "Число", []),
                   new_std_attr("НомерПринятого", "Число", [])]
    if obj_type == "BusinessProcess":
        result += [new_std_attr("Стартован", "Булево", []),
                   new_std_attr("Завершен", "Булево", []),
                   new_std_attr("ВедущаяЗадача", "ЗадачаСсылка", [])]
    if obj_type == "Task":
        result += [new_std_attr("Выполнена", "Булево", []),
                   new_std_attr("БизнесПроцесс", "БизнесПроцессСсылка", []),
                   new_std_attr("ТочкаМаршрута", "БизнесПроцессТочкаМаршрутаСсылка", [])]
    if obj_type == "ChartOfAccounts":
        result += [new_std_attr("Вид", "ВидСчета", []),
                   new_std_attr("Забалансовый", "Булево", []),
                   new_std_attr("Порядок", "Число", [])]
    if obj_type == "ChartOfCalculationTypes":
        result.append(new_std_attr("ПериодДействияБазовый", "Булево", []))
    if obj_type in ("Catalog", "ChartOfCharacteristicTypes", "ChartOfAccounts", "ChartOfCalculationTypes"):
        result += [new_std_attr("Предопределенный", "Булево", []),
                   new_std_attr("ИмяПредопределенныхДанных", "Строка", [])]
    return result


def get_subscription_sources(source_node):
    """Subscription sources come as explicit types (v8:Type) AND sets (v8:TypeSet:
    a defined type or a whole class "all documents"). One XPath pass, document order.
    Explicit types are separate so overview can collapse their count; sets are few
    and always named."""
    types = []
    sets = []
    for node in find_all(source_node, "v8:Type | v8:TypeSet"):
        local = etree.QName(node.tag).localname
        if local == "TypeSet":
            sets.append(format_single_type_set(inner_text(node)))
        else:
            types.append(format_source_type(inner_text(node)))
    return types, sets


def get_http_endpoints(child_objs):
    result = []
    for tpl in find_all(child_objs, "md:URLTemplate"):
        tp = find(tpl, "md:Properties")
        tpl_name = inner_text(find(tp, "md:Name"))
        template = inner_text(find(tp, "md:Template"))
        methods = []
        tpl_co = find(tpl, "md:ChildObjects")
        if tpl_co is not None:
            for m in find_all(tpl_co, "md:Method"):
                mp = find(m, "md:Properties")
                http_method = inner_text(find(mp, "md:HTTPMethod"))
                handler = inner_text(find(mp, "md:Handler"))
                methods.append({"HTTPMethod": http_method, "Handler": handler,
                                "Name": inner_text(find(mp, "md:Name"))})
        result.append({"Name": tpl_name, "Template": template, "Methods": methods})
    return result


def get_ws_operations(child_objs):
    result = []
    for op in find_all(child_objs, "md:Operation"):
        oprops = find(op, "md:Properties")
        op_name = inner_text(find(oprops, "md:Name"))
        ret_type_el = find(oprops, "md:XDTOReturningValueType")
        ret_str = inner_text(ret_type_el) if ret_type_el is not None and inner_text(ret_type_el) else "void"
        proc_name_el = find(oprops, "md:ProcedureName")
        params = []
        op_co = find(op, "md:ChildObjects")
        if op_co is not None:
            for p in find_all(op_co, "md:Parameter"):
                pp = find(p, "md:Properties")
                p_name = inner_text(find(pp, "md:Name"))
                p_type_el = find(pp, "md:XDTOValueType")
                p_type_str = inner_text(p_type_el) if p_type_el is not None else "?"
                dir_el = find(pp, "md:TransferDirection")
                dir_str = f" [{inner_text(dir_el).lower()}]" if dir_el is not None and inner_text(dir_el) != "In" else ""
                params.append(f"{p_name}: {p_type_str}{dir_str}")
        param_str = ", ".join(params)
        result.append({"Name": op_name, "Params": param_str, "ReturnType": ret_str,
                        "ProcName": inner_text(proc_name_el) if proc_name_el is not None else ""})
    return result


# ── Support status of this object (Ext/ParentConfigurations.bin) ──
# See docs/1c-support-state-spec.md. Walks up to the config root, decodes the
# object's support rule. Never throws — degrades to "не на поддержке".
def get_object_support_status(obj_uuid):
    try:
        d = os.path.dirname(object_path)
        bin_path = None
        for _ in range(8):
            if not d:
                break
            cand = os.path.join(d, "Ext", "ParentConfigurations.bin")
            if os.path.exists(cand) or os.path.exists(os.path.join(d, "Configuration.xml")):
                bin_path = cand
                break
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
        if not bin_path or not os.path.exists(bin_path):
            return "не на поддержке"
        data = open(bin_path, "rb").read()
        if len(data) <= 32:
            return "снято с поддержки (правки свободны)"
        if data[:3] == b"\xef\xbb\xbf":
            data = data[3:]
        text = data.decode("utf-8", "replace")
        h = re.match(r"\{6,(\d+),(\d+),", text)
        if not h:
            return "не на поддержке"
        g = int(h.group(1))
        k = int(h.group(2))
        if k == 0:
            return "снято с поддержки (правки свободны)"
        if g == 1:
            return "конфигурация read-only (возможность изменения выключена) — правки невозможны без включения"
        if not obj_uuid:
            return "не на поддержке"
        best = None
        for m in re.finditer(r"([0-2]),0," + re.escape(obj_uuid.lower()), text):
            f1 = int(m.group(1))
            if best is None or f1 < best:
                best = f1
        if best is None:
            return "не на поддержке"
        return {
            0: "на замке — прямая правка сломает обновления; дорабатывай через cfe-* либо включи редактирование объекта",
            1: "редактируется с сохранением поддержки",
            2: "снято с поддержки (правки свободны)",
        }.get(best, "не на поддержке")
    except Exception:
        return "не на поддержке"


# ── Extract metadata ─────────────────────────────────────────

props = find(type_node, "md:Properties")
child_objs = find(type_node, "md:ChildObjects")
obj_name = inner_text(find(props, "md:Name"))
syn_node = find(props, "md:Synonym")
synonym = get_ml_text(syn_node)

# Presentations (type-choice dialogs show "Представление объекта" as the ref type name)
obj_presentation = get_ml_text(find(props, "md:ObjectPresentation"))
ext_obj_presentation = get_ml_text(find(props, "md:ExtendedObjectPresentation"))
list_presentation = get_ml_text(find(props, "md:ListPresentation"))
ext_list_presentation = get_ml_text(find(props, "md:ExtendedListPresentation"))

# Reference (ref-typed) metadata objects — those with a ...Ref type
ref_md_types = {"Catalog", "Document", "Enum", "ChartOfAccounts",
                "ChartOfCharacteristicTypes", "ChartOfCalculationTypes",
                "ExchangePlan", "BusinessProcess", "Task"}
is_ref_object = md_type in ref_md_types

# Effective type presentation: ObjectPresentation -> Synonym -> Name
type_presentation = obj_presentation or synonym or obj_name

# ── Handle -Name drill-down ──────────────────────────────────

drill_done = False

if drill_name and child_objs is not None:
    # Search in attributes/dimensions/resources
    attr_tags = ["Attribute", "Dimension", "Resource"]
    for tag in attr_tags:
        if drill_done:
            break
        for attr in find_all(child_objs, f"md:{tag}"):
            ap = find(attr, "md:Properties")
            if ap is None:
                continue
            an = inner_text(find(ap, "md:Name"))
            if an == drill_name:
                tag_ru = {"Attribute": "Реквизит", "Dimension": "Измерение", "Resource": "Ресурс"}[tag]
                out(f"{tag_ru}: {an}")
                type_str = format_type(find(ap, "md:Type"))
                out(f"  Тип: {type_str}")
                fc = find(ap, "md:FillChecking")
                out(f"  Обязательный: {'да' if fc is not None and inner_text(fc) == 'ShowError' else 'нет'}")
                idx = find(ap, "md:Indexing")
                idx_val = inner_text(idx) if idx is not None else "DontIndex"
                if idx_val == "DontIndex" or not idx_val:
                    idx_ru = "нет"
                elif idx_val == "Index":
                    idx_ru = "Индекс"
                elif idx_val == "IndexWithAdditionalOrder":
                    idx_ru = "Индекс с доп. упорядочиванием"
                else:
                    idx_ru = idx_val
                out(f"  Индексирование: {idx_ru}")
                ml = find(ap, "md:MultiLine")
                if ml is not None and inner_text(ml) == "true":
                    out("  Многострочный: да")
                use = find(ap, "md:Use")
                if use is not None and inner_text(use) != "ForItem":
                    use_val = inner_text(use)
                    use_ru = {"ForFolder": "для папок", "ForFolderAndItem": "для папок и элементов"}.get(use_val, use_val)
                    out(f"  Использование: {use_ru}")
                fv = find(ap, "md:FillValue")
                if fv is not None and fv.get(f"{{{XSI_NS}}}nil") != "true" and inner_text(fv):
                    fv_text = inner_text(fv)
                    if fv_text.endswith(".EmptyRef"):
                        fv_text = "Пустая ссылка"
                    elif fv_text == "false":
                        fv_text = "Ложь"
                    elif fv_text == "true":
                        fv_text = "Истина"
                    out(f"  Значение заполнения: {fv_text}")
                else:
                    out("  Значение заполнения: \u2014")
                if tag == "Dimension":
                    master = find(ap, "md:Master")
                    out(f"  Ведущее: {'да' if master is not None and inner_text(master) == 'true' else 'нет'}")
                    mf = find(ap, "md:MainFilter")
                    out(f"  Основной отбор: {'да' if mf is not None and inner_text(mf) == 'true' else 'нет'}")
                syn_a = find(ap, "md:Synonym")
                syn_text = get_ml_text(syn_a)
                if syn_text and syn_text != an:
                    out(f"  Синоним: {syn_text}")
                drill_done = True
                break

    # Search in tabular sections
    if not drill_done:
        for ts in find_all(child_objs, "md:TabularSection"):
            tp = find(ts, "md:Properties")
            tn = inner_text(find(tp, "md:Name"))
            if tn == drill_name:
                ts_co = find(ts, "md:ChildObjects")
                cols = get_attributes(ts_co) if ts_co is not None else []
                out(f"ТЧ: {tn} ({len(cols)} {decline_cols(len(cols))}):")
                if cols:
                    ml = get_max_name_len(cols)
                    for c in cols:
                        out(format_attr_line(c, ml))
                drill_done = True
                break

    # Search in enum values
    if not drill_done:
        for ev in find_all(child_objs, "md:EnumValue"):
            ep = find(ev, "md:Properties")
            en = inner_text(find(ep, "md:Name"))
            if en == drill_name:
                syn_e = find(ep, "md:Synonym")
                syn_text = get_ml_text(syn_e)
                out(f"Значение перечисления: {en}")
                if syn_text:
                    out(f'  Синоним: "{syn_text}"')
                cm = find(ep, "md:Comment")
                if cm is not None and inner_text(cm):
                    out(f"  Комментарий: {inner_text(cm)}")
                drill_done = True
                break

    # Search in HTTPService URLTemplates
    if not drill_done and md_type == "HTTPService":
        for tpl in find_all(child_objs, "md:URLTemplate"):
            tp = find(tpl, "md:Properties")
            if inner_text(find(tp, "md:Name")) == drill_name:
                template = inner_text(find(tp, "md:Template"))
                out(f"Шаблон URL: {drill_name}")
                out(f"  Путь: {template}")
                tpl_co = find(tpl, "md:ChildObjects")
                if tpl_co is not None:
                    for m in find_all(tpl_co, "md:Method"):
                        mp = find(m, "md:Properties")
                        http_method = inner_text(find(mp, "md:HTTPMethod"))
                        handler = inner_text(find(mp, "md:Handler"))
                        out(f"  {http_method} \u2192 {handler}")
                drill_done = True
                break

    # Search in WebService Operations
    if not drill_done and md_type == "WebService":
        for op in find_all(child_objs, "md:Operation"):
            oprops = find(op, "md:Properties")
            if inner_text(find(oprops, "md:Name")) == drill_name:
                out(f"Операция: {drill_name}")
                ret_type_el = find(oprops, "md:XDTOReturningValueType")
                out(f"  Возвращает: {inner_text(ret_type_el) if ret_type_el is not None and inner_text(ret_type_el) else 'void'}")
                proc_name_el = find(oprops, "md:ProcedureName")
                if proc_name_el is not None and inner_text(proc_name_el):
                    out(f"  Процедура: {inner_text(proc_name_el)}")
                comment_el = find(oprops, "md:Comment")
                if comment_el is not None and inner_text(comment_el):
                    out(f"  Комментарий: {inner_text(comment_el)}")
                op_co = find(op, "md:ChildObjects")
                if op_co is not None:
                    params_els = find_all(op_co, "md:Parameter")
                    if params_els:
                        out("  Параметры:")
                        for p in params_els:
                            pp = find(p, "md:Properties")
                            p_name = inner_text(find(pp, "md:Name"))
                            p_type_el = find(pp, "md:XDTOValueType")
                            dir_el = find(pp, "md:TransferDirection")
                            dir_str = f" [{inner_text(dir_el).lower()}]" if dir_el is not None and inner_text(dir_el) != "In" else ""
                            out(f"    {p_name}: {inner_text(p_type_el) if p_type_el is not None else '?'}{dir_str}")
                drill_done = True
                break

    if not drill_done:
        # Drill-down by a standard attribute: its type/obligation is not in the
        # attribute lists, so look it up in the standard-attribute model.
        std_all = get_standard_attributes(props, md_type, "full") + \
            get_standard_attributes_full(props, md_type, obj_name)
        for sattr in std_all:
            if sattr["Name"] == drill_name:
                out(f"Стандартный реквизит: {drill_name}")
                out(f"Тип: {sattr['Type']}{sattr['Flags']}")
                drill_done = True
                break

    if not drill_done:
        print(f"[ERROR] '{drill_name}' not found in {obj_name}")
        sys.exit(1)

# ── Main output (not drill-down) ─────────────────────────────

if not drill_done:
    # Build header
    header = f"=== {ru_type_name}: {obj_name}"
    if synonym and synonym != obj_name:
        header += f' \u2014 "{synonym}"'
    header += " ==="
    out(header)
    out(f"Поддержка: {get_object_support_status(type_node.get('uuid', ''))}")

    # Type presentation (ref objects)
    if is_ref_object:
        out(f"Представление типа: {type_presentation}")
        if mode == "full":
            if obj_presentation:
                out(f"Представление объекта: {obj_presentation}")
            if ext_obj_presentation:
                out(f"Расширенное представление объекта: {ext_obj_presentation}")
            if list_presentation:
                out(f"Представление списка: {list_presentation}")
            if ext_list_presentation:
                out(f"Расширенное представление списка: {ext_list_presentation}")

    if mode == "brief":
        # Attributes
        attrs = get_attributes(child_objs) if child_objs is not None else []
        if attrs:
            names = ", ".join(a["Name"] for a in attrs)
            out(f"Реквизиты ({len(attrs)}): {names}")

        # Dimensions/Resources for registers
        if md_type.endswith("Register"):
            dims = get_attributes(child_objs, "Dimension", True) if child_objs is not None else []
            if dims:
                names = ", ".join(d["Name"] for d in dims)
                out(f"Измерения ({len(dims)}): {names}")
            res = get_attributes(child_objs, "Resource") if child_objs is not None else []
            if res:
                names = ", ".join(r["Name"] for r in res)
                out(f"Ресурсы ({len(res)}): {names}")

        # Tabular sections
        tss = get_tabular_sections(child_objs) if child_objs is not None else []
        if tss:
            ts_parts = [f"{t['Name']}({t['ColCount']})" for t in tss]
            out(f"ТЧ ({len(tss)}): {', '.join(ts_parts)}")

        # Enum values
        if md_type == "Enum" and child_objs is not None:
            vals = []
            for ev in find_all(child_objs, "md:EnumValue"):
                ep = find(ev, "md:Properties")
                vals.append(inner_text(find(ep, "md:Name")))
            if vals:
                out(f"Значения ({len(vals)}): {', '.join(vals)}")

        # DefinedType brief
        if md_type == "DefinedType":
            type_node2 = find(props, "md:Type")
            if type_node2 is not None:
                types = []
                for t in find_all(type_node2, "v8:Type"):
                    types.append(format_single_type(inner_text(t), type_node2))
                if types:
                    out(f"Типы ({len(types)}): {', '.join(types)}")

        # CommonModule brief
        if md_type == "CommonModule":
            flags = []
            for flag_name, flag_label in [("Global", "Глобальный"), ("Server", "Сервер"),
                                           ("ServerCall", "Вызов сервера"),
                                           ("ClientManagedApplication", "Клиент управляемое"),
                                           ("ClientOrdinaryApplication", "Обычный клиент"),
                                           ("ExternalConnection", "Внешнее соединение"),
                                           ("Privileged", "Привилегированный")]:
                n = find(props, f"md:{flag_name}")
                if n is not None and inner_text(n) == "true":
                    flags.append(flag_label)
            reuse = find(props, "md:ReturnValuesReuse")
            if reuse is not None and inner_text(reuse) != "DontUse":
                reuse_ru = reuse_map.get(inner_text(reuse), inner_text(reuse))
                flags.append(f"Повторное использование: {reuse_ru}")
            if flags:
                out(" | ".join(flags))

        # ScheduledJob brief
        if md_type == "ScheduledJob":
            method = find(props, "md:MethodName")
            if method is not None and inner_text(method):
                m_name = inner_text(method)
                m2 = re.match(r'^CommonModule\.(.+)$', m_name)
                if m2:
                    m_name = m2.group(1)
                out(f"Метод: {m_name}")
            sj_parts = []
            use = find(props, "md:Use")
            sj_parts.append(f"Использование: {'да' if use is not None and inner_text(use) == 'true' else 'нет'}")
            predef = find(props, "md:Predefined")
            sj_parts.append(f"Предопределённое: {'да' if predef is not None and inner_text(predef) == 'true' else 'нет'}")
            restart_cnt = find(props, "md:RestartCountOnFailure")
            restart_int = find(props, "md:RestartIntervalOnFailure")
            if restart_cnt is not None and inner_text(restart_cnt).isdigit() and int(inner_text(restart_cnt)) > 0:
                sj_parts.append(f"Перезапуск: {inner_text(restart_cnt)} (через {inner_text(restart_int)} сек)")
            out(" | ".join(sj_parts))

        # EventSubscription brief
        if md_type == "EventSubscription":
            es_parts = []
            event = find(props, "md:Event")
            if event is not None and inner_text(event):
                ev_ru = event_map.get(inner_text(event), inner_text(event))
                es_parts.append(f"Событие: {ev_ru}")
            handler = find(props, "md:Handler")
            if handler is not None and inner_text(handler):
                h_name = inner_text(handler)
                m2 = re.match(r'^CommonModule\.(.+)$', h_name)
                if m2:
                    h_name = m2.group(1)
                es_parts.append(f"Обработчик: {h_name}")
            source = find(props, "md:Source")
            if source is not None:
                src_types, src_sets = get_subscription_sources(source)
                total = len(src_types) + len(src_sets)
                if total > 0:
                    parts2 = list(src_sets)
                    if src_types:
                        parts2.append(f"явных типов: {len(src_types)}")
                    es_parts.append(f"Источники ({total}): {', '.join(parts2)}")
            if es_parts:
                out(" | ".join(es_parts))

        # HTTPService brief
        if md_type == "HTTPService":
            root_url = find(props, "md:RootURL")
            if root_url is not None and inner_text(root_url):
                out(f"Корневой URL: /{inner_text(root_url)}")
            if child_objs is not None:
                endpoints = get_http_endpoints(child_objs)
                if endpoints:
                    total_methods = sum(len(ep["Methods"]) for ep in endpoints)
                    out(f"Шаблоны: {len(endpoints)} | Методы: {total_methods}")

        # WebService brief
        if md_type == "WebService":
            ns_url = find(props, "md:Namespace")
            if ns_url is not None and inner_text(ns_url):
                out(f"Пространство имён: {inner_text(ns_url)}")
            if child_objs is not None:
                ops = get_ws_operations(child_objs)
                if ops:
                    out(f"Операции: {len(ops)}")

    else:
        # mode: overview / full

        # Document-specific header
        if md_type == "Document":
            num_type = find(props, "md:NumberType")
            num_len = find(props, "md:NumberLength")
            num_per = find(props, "md:NumberPeriodicity")
            auto_num = find(props, "md:Autonumbering")
            posting = find(props, "md:Posting")
            parts = []
            if num_type is not None and num_len is not None:
                nt = "Строка" if inner_text(num_type) == "String" else "Число"
                piece = f"Номер: {nt}({inner_text(num_len)})"
                if num_per is not None:
                    per_ru = number_period_map.get(inner_text(num_per), inner_text(num_per))
                    piece += f", {per_ru}"
                if auto_num is not None and inner_text(auto_num) == "true":
                    piece += ", авто"
                parts.append(piece)
            if posting is not None:
                parts.append(f"Проведение: {'да' if inner_text(posting) == 'Allow' else 'нет'}")
            if parts:
                out(" | ".join(parts))

        # Catalog-specific header
        if md_type == "Catalog":
            parts = []
            hier = find(props, "md:Hierarchical")
            if hier is not None and inner_text(hier) == "true":
                ht = find(props, "md:HierarchyType")
                ht_text = "группы и элементы" if ht is not None and inner_text(ht) == "HierarchyFoldersAndItems" else "элементы"
                limit_node = find(props, "md:LimitLevelCount")
                level_node = find(props, "md:LevelCount")
                if limit_node is not None and inner_text(limit_node) == "true" and level_node is not None:
                    ht_text += f", уровней: {inner_text(level_node)}"
                else:
                    ht_text += ", без ограничения уровней"
                parts.append(f"Иерархический: {ht_text}")
            code_len = find(props, "md:CodeLength")
            desc_len = find(props, "md:DescriptionLength")
            if code_len is not None and inner_text(code_len).isdigit() and int(inner_text(code_len)) > 0:
                parts.append(f"Код({inner_text(code_len)})")
            if desc_len is not None and inner_text(desc_len).isdigit() and int(inner_text(desc_len)) > 0:
                parts.append(f"Наименование({inner_text(desc_len)})")
            if parts:
                out(" | ".join(parts))

        # Register-specific header
        if md_type.endswith("Register"):
            parts = []
            if md_type == "InformationRegister":
                per = find(props, "md:InformationRegisterPeriodicity")
                if per is not None:
                    per_ru = period_map.get(inner_text(per), inner_text(per))
                    parts.append(f"Периодичность: {per_ru}")
                wm = find(props, "md:WriteMode")
                if wm is not None:
                    wm_ru = write_mode_map.get(inner_text(wm), inner_text(wm))
                    parts.append(f"Запись: {wm_ru}")
            if md_type == "AccumulationRegister":
                reg_kind = find(props, "md:RegisterType")
                if reg_kind is not None:
                    rk_val = inner_text(reg_kind)
                    rk_ru = {"Balances": "остатки", "Turnovers": "обороты"}.get(rk_val, rk_val)
                    parts.append(f"Вид: {rk_ru}")
            if parts:
                out(" | ".join(parts))

        # Constant
        if md_type == "Constant":
            type_str = format_type(find(props, "md:Type"))
            if type_str:
                out(f"Тип: {type_str}")

        # Report: MainDataCompositionSchema
        if md_type == "Report":
            main_dcs = find(props, "md:MainDataCompositionSchema")
            if main_dcs is not None and inner_text(main_dcs):
                dcs_name = inner_text(main_dcs)
                m2 = re.search(r'\.Template\.(.+)$', dcs_name)
                if m2:
                    dcs_name = m2.group(1)
                out(f"Основная СКД: {dcs_name}")

        # DefinedType
        if md_type == "DefinedType":
            type_node2 = find(props, "md:Type")
            if type_node2 is not None:
                types = []
                for t in find_all(type_node2, "v8:Type"):
                    types.append(format_single_type(inner_text(t), type_node2))
                if types:
                    out(f"Типы ({len(types)}):")
                    for t in types:
                        out(f"  {t}")

        # CommonModule
        if md_type == "CommonModule":
            flags = []
            for flag_name, flag_label in [("Global", "Глобальный"), ("Server", "Сервер"),
                                           ("ServerCall", "Вызов сервера"),
                                           ("ClientManagedApplication", "Клиент управляемое"),
                                           ("ClientOrdinaryApplication", "Обычный клиент"),
                                           ("ExternalConnection", "Внешнее соединение"),
                                           ("Privileged", "Привилегированный")]:
                n = find(props, f"md:{flag_name}")
                if n is not None and inner_text(n) == "true":
                    flags.append(flag_label)
            reuse = find(props, "md:ReturnValuesReuse")
            if reuse is not None and inner_text(reuse) != "DontUse":
                reuse_ru = reuse_map.get(inner_text(reuse), inner_text(reuse))
                flags.append(f"Повторное использование: {reuse_ru}")
            if flags:
                out(" | ".join(flags))

        # ScheduledJob
        if md_type == "ScheduledJob":
            method = find(props, "md:MethodName")
            if method is not None and inner_text(method):
                m_name = inner_text(method)
                m2 = re.match(r'^CommonModule\.(.+)$', m_name)
                if m2:
                    m_name = m2.group(1)
                out(f"Метод: {m_name}")
            sj_parts = []
            use = find(props, "md:Use")
            sj_parts.append(f"Использование: {'да' if use is not None and inner_text(use) == 'true' else 'нет'}")
            predef = find(props, "md:Predefined")
            sj_parts.append(f"Предопределённое: {'да' if predef is not None and inner_text(predef) == 'true' else 'нет'}")
            restart_cnt = find(props, "md:RestartCountOnFailure")
            restart_int = find(props, "md:RestartIntervalOnFailure")
            if restart_cnt is not None and inner_text(restart_cnt).isdigit() and int(inner_text(restart_cnt)) > 0:
                sj_parts.append(f"Перезапуск: {inner_text(restart_cnt)} (через {inner_text(restart_int)} сек)")
            out(" | ".join(sj_parts))

        # EventSubscription
        if md_type == "EventSubscription":
            event = find(props, "md:Event")
            if event is not None and inner_text(event):
                ev_ru = event_map.get(inner_text(event), inner_text(event))
                out(f"Событие: {ev_ru}")
            handler = find(props, "md:Handler")
            if handler is not None and inner_text(handler):
                h_name = inner_text(handler)
                m2 = re.match(r'^CommonModule\.(.+)$', h_name)
                if m2:
                    h_name = m2.group(1)
                out(f"Обработчик: {h_name}")
            source = find(props, "md:Source")
            if source is not None:
                src_types, src_sets = get_subscription_sources(source)
                total = len(src_types) + len(src_sets)
                if total > 0:
                    out(f"Источники ({total}):")
                    # full prints everything (that is what the mode is for; the pager
                    # bounds the length); overview collapses more than 5 explicit types.
                    list_types = mode == "full" or len(src_types) <= _composed_type_threshold
                    if list_types:
                        for s in src_types:
                            out(f"  {s}")
                    for s in src_sets:
                        out(f"  {s}")
                    if not list_types:
                        out(f"  явных типов: {len(src_types)} (-Mode full)")

        # HTTPService
        if md_type == "HTTPService":
            root_url = find(props, "md:RootURL")
            if root_url is not None and inner_text(root_url):
                out(f"Корневой URL: /{inner_text(root_url)}")
            if child_objs is not None:
                endpoints = get_http_endpoints(child_objs)
                if endpoints:
                    out("")
                    out(f"Шаблоны URL ({len(endpoints)}):")
                    for ep in endpoints:
                        out(f"  {ep['Template']}")
                        for m in ep["Methods"]:
                            out(f"    {m['HTTPMethod'].ljust(6)} \u2192 {m['Handler']}")

        # WebService
        if md_type == "WebService":
            ns_url = find(props, "md:Namespace")
            if ns_url is not None and inner_text(ns_url):
                out(f"Пространство имён: {inner_text(ns_url)}")
            if child_objs is not None:
                ops = get_ws_operations(child_objs)
                if ops:
                    out("")
                    out(f"Операции ({len(ops)}):")
                    for op in ops:
                        out(f"  {op['Name']}({op['Params']}) \u2192 {op['ReturnType']}")

        # Enum values
        if md_type == "Enum" and child_objs is not None:
            vals = []
            for ev in find_all(child_objs, "md:EnumValue"):
                ep = find(ev, "md:Properties")
                v_name = inner_text(find(ep, "md:Name"))
                v_syn = get_ml_text(find(ep, "md:Synonym"))
                vals.append({"Name": v_name, "Synonym": v_syn})
            if vals:
                out("")
                out(f"Значения ({len(vals)}):")
                ml = get_max_name_len(vals)
                for v in vals:
                    padded = v["Name"].ljust(ml)
                    syn_text = f'"{v["Synonym"]}"' if v["Synonym"] and v["Synonym"] != v["Name"] else ""
                    out(f"  {padded} {syn_text}")

        # Standard attributes: overview shows the ones set by object properties;
        # full adds the predictable fields useful in a query.
        std_attrs = get_standard_attributes(props, md_type, mode)
        if mode == "full":
            std_attrs += get_standard_attributes_full(props, md_type, obj_name)
        if std_attrs:
            out("")
            out("Стандартные реквизиты:")
            ml = get_max_name_len(std_attrs)
            for sattr in std_attrs:
                out(format_attr_line(sattr, ml))

        # Dimensions (registers)
        if md_type.endswith("Register") and child_objs is not None:
            dims = get_attributes(child_objs, "Dimension", True)
            if dims:
                out("")
                out(f"Измерения ({len(dims)}):")
                ml = get_max_name_len(dims)
                for d in dims:
                    out(format_attr_line(d, ml))

        # Resources (registers)
        if md_type.endswith("Register") and child_objs is not None:
            res = get_attributes(child_objs, "Resource")
            if res:
                out("")
                out(f"Ресурсы ({len(res)}):")
                ml = get_max_name_len(res)
                for r in res:
                    out(format_attr_line(r, ml))

        # External data source: tables and functions
        if md_type == "ExternalDataSource":
            dlcm = find(props, "md:DataLockControlMode")
            if dlcm is not None and inner_text(dlcm):
                out(f"Блокировка данных: {inner_text(dlcm)}")
            if child_objs is not None:
                tables = get_simple_children(child_objs, "Table")
                if tables:
                    out("")
                    out(f"Таблицы ({len(tables)}): {', '.join(tables)}")
                fns = find_all(child_objs, "md:Function")
                if fns:
                    out("")
                    out(f"Функции ({len(fns)}):")
                    for fn in fns:
                        fp = find(fn, "md:Properties")
                        if fp is None:
                            continue
                        fn_name = inner_text(find(fp, "md:Name"))
                        fn_expr = find(fp, "md:ExpressionInDataSource")
                        fn_type = format_type(find(fp, "md:Type"))
                        ret = find(fp, "md:ReturnValue")
                        ret_text = "процедура" if ret is not None and inner_text(ret) == "false" else fn_type
                        expr = inner_text(fn_expr) if fn_expr is not None else ""
                        out(f"  {fn_name} → {expr}" + (f" : {ret_text}" if ret_text else ""))

        # External data source table: properties and fields
        if md_type == "Table":
            def g(tag):
                node = find(props, f"md:{tag}")
                return inner_text(node) if node is not None else ""

            def short(ref):
                return ref.split(".")[-1] if ref else ""

            head = []
            table_type = g("TableType")
            head.append("Вид: " + ("выражение" if table_type == "Expression" else "таблица"))
            src = g("ExpressionInDataSource") if table_type == "Expression" else g("NameInDataSource")
            if src:
                head.append(f"в источнике: {src}")
            head.append("данные: " + ("объектные" if g("TableDataType") == "ObjectData" else "необъектные"))
            if g("ReadOnly") == "true":
                head.append("только чтение")
            out(" | ".join(head))
            refs = []
            keys = [short(inner_text(f)) for f in find_all(props, "md:KeyFields/xr:Field")]
            if keys:
                refs.append(f"ключ: {', '.join(keys)}")
            for tag, label in (("PresentationField", "представление"), ("ParentField", "родитель"),
                               ("DataVersionField", "версия данных")):
                value = short(g(tag))
                if value:
                    refs.append(f"{label}: {value}")
            ibs = [short(inner_text(f)) for f in find_all(props, "md:InputByString/xr:Field")]
            if ibs:
                refs.append(f"ввод по строке: {', '.join(ibs)}")
            if refs:
                out(" | ".join(refs))
            if child_objs is not None:
                fields = get_attributes(child_objs, "Field")
                if fields:
                    out("")
                    out(f"Поля ({len(fields)}):")
                    ml = get_max_name_len(fields)
                    for f in fields:
                        fp = f["Props"]
                        marks = []
                        nids = fp.find(f"{{{NS['md']}}}NameInDataSource")
                        if nids is not None and nids.text and nids.text != f["Name"]:
                            marks.append(f"→ {nids.text}")
                        if (fp.findtext(f"{{{NS['md']}}}ReadOnly") or "") == "true":
                            marks.append("только чтение")
                        if (fp.findtext(f"{{{NS['md']}}}AllowNull") or "") == "true":
                            marks.append("NULL")
                        tail = f"  [{', '.join(marks)}]" if marks else ""
                        out(f"  {f['Name'].ljust(ml)} {f['Type']}{tail}")

        # Attributes
        if child_objs is not None and md_type != "Enum":
            attrs = get_attributes(child_objs)
            if attrs:
                out("")
                out(f"Реквизиты ({len(attrs)}):")
                sorted_attrs = sort_attrs_ref_first(attrs)
                ml = get_max_name_len(sorted_attrs)
                for a in sorted_attrs:
                    out(format_attr_line(a, ml))

        # Tabular sections
        if child_objs is not None and md_type != "Enum":
            tss = get_tabular_sections(child_objs)
            if tss:
                if mode == "full":
                    for ts in tss:
                        out("")
                        out(f"ТЧ {ts['Name']} ({ts['ColCount']} {decline_cols(ts['ColCount'])}):")
                        if ts["ColCount"] > 0:
                            sorted_cols = sort_attrs_ref_first(ts["Columns"])
                            ml = get_max_name_len(sorted_cols)
                            for c in sorted_cols:
                                out(format_attr_line(c, ml))
                else:
                    out("")
                    ts_parts = [f"{t['Name']}({t['ColCount']})" for t in tss]
                    out(f"ТЧ ({len(tss)}): {', '.join(ts_parts)}")

        # Forms/Templates/Commands in overview for Reports & DataProcessors
        if mode == "overview" and child_objs is not None and md_type in ("Report", "DataProcessor"):
            forms = get_simple_children(child_objs, "Form")
            if forms:
                out(f"Формы: {', '.join(forms)}")
            templates = get_simple_children(child_objs, "Template")
            if templates:
                out(f"Макеты: {', '.join(templates)}")
            commands = get_simple_children(child_objs, "Command")
            if commands:
                out(f"Команды: {', '.join(commands)}")

        # Full mode: additional sections
        if mode == "full" and child_objs is not None:
            # Register records (documents)
            if md_type == "Document":
                reg_recs = []
                for item in find_all(props, "md:RegisterRecords/xr:Item"):
                    raw = inner_text(item)
                    m2 = re.match(r'^(\w+)\.(.+)$', raw)
                    if m2:
                        prefix = m2.group(1)
                        rname = m2.group(2)
                        short = reg_type_map.get(prefix, prefix)
                        reg_recs.append(f"{short}.{rname}")
                    else:
                        reg_recs.append(raw)
                if reg_recs:
                    out("")
                    out(f"Движения ({len(reg_recs)}): {', '.join(reg_recs)}")

                # BasedOn
                based_on = []
                for item in find_all(props, "md:BasedOn/xr:Item"):
                    raw = inner_text(item)
                    m2 = re.match(r'^\w+\.(.+)$', raw)
                    if m2:
                        based_on.append(m2.group(1))
                    else:
                        based_on.append(raw)
                if based_on:
                    out(f"Ввод на основании: {', '.join(based_on)}")

            # Forms
            forms = get_simple_children(child_objs, "Form")
            if forms:
                out(f"Формы: {', '.join(forms)}")

            # Templates
            templates = get_simple_children(child_objs, "Template")
            if templates:
                out(f"Макеты: {', '.join(templates)}")

            # Commands
            commands = get_simple_children(child_objs, "Command")
            if commands:
                out(f"Команды: {', '.join(commands)}")

# Collapsed composition hint and the unique type-set glossary.
if not drill_done and mode != "brief":
    if _collapsed_names:
        hints = ", ".join(f"-Name {n}" for n in _collapsed_names)
        out("")
        out(f"Полный состав типов: {hints}")
    if _type_set_glossary:
        glossary = get_type_set_glossary_lines()
        if glossary:
            out("")
            out("Множества типов в составе:")
            for line in glossary:
                out(line)

# ── Pagination and output ────────────────────────────────────

total_lines = len(lines)
out_lines = lines[:]

if offset > 0:
    if offset >= total_lines:
        print(f"[INFO] Offset {offset} exceeds total lines ({total_lines}). Nothing to show.")
        sys.exit(0)
    out_lines = out_lines[offset:]

if limit > 0 and len(out_lines) > limit:
    shown = out_lines[:limit]
    remaining = total_lines - offset - limit
    shown.append("")
    shown.append(f"[ОБРЕЗАНО] Показано {limit} из {total_lines} строк. Используйте -Offset {offset + limit} для продолжения.")
    out_lines = shown

def _guard_out_file(path):
    """Read-only report writer: never overwrite the inspected source tree.

    Local hardening (canonical .ps1 has no such guard): resolve the target with
    realpath, refuse a target inside the dump root, the object file itself, a
    symlink target and an existing hardlink to any file of the dump (realpath does
    not reveal a hardlink's inode alias).
    """
    real = os.path.realpath(path)
    obj_real = os.path.realpath(object_path)
    if real == obj_real:
        print(f"[ERROR] refusing -OutFile over the inspected object: {path}", file=sys.stderr)
        sys.exit(1)
    dump_root = None
    if md_type not in ("ExternalDataProcessor", "ExternalReport"):
        d = os.path.dirname(obj_real)
        while d:
            if os.path.isfile(os.path.join(d, "Configuration.xml")):
                dump_root = os.path.realpath(d)
                break
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
    else:
        dump_root = os.path.dirname(obj_real)
    if dump_root:
        try:
            inside = os.path.commonpath([dump_root, real]) == dump_root
        except ValueError:
            inside = False
        if inside:
            print(f"[ERROR] refusing -OutFile inside the source dump: {path}", file=sys.stderr)
            sys.exit(1)
    if os.path.lexists(path):
        if os.path.islink(path):
            print(f"[ERROR] refusing -OutFile through a symlink: {path}", file=sys.stderr)
            sys.exit(1)
        st = os.stat(path)
        if st.st_nlink > 1 and dump_root:
            for dirpath, _dirs, files in os.walk(dump_root):
                for fname in files:
                    try:
                        fs = os.stat(os.path.join(dirpath, fname))
                    except OSError:
                        continue
                    if fs.st_ino == st.st_ino and fs.st_dev == st.st_dev:
                        print(f"[ERROR] refusing -OutFile hardlinked into the source dump: {path}",
                              file=sys.stderr)
                        sys.exit(1)
    return real


if out_file:
    if not os.path.isabs(out_file):
        out_file = os.path.join(os.getcwd(), out_file)
    out_file = _guard_out_file(out_file)
    with open(out_file, "w", encoding="utf-8-sig") as f:
        f.write("\n".join(out_lines))
    print(f"Output written to {out_file}")
else:
    for ln in out_lines:
        print(ln)
