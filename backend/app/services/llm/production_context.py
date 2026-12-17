"""Lossless context encoding for the HTTP application, independent of evaluation.

No retrieval, truncation, rule deletion or authorization inference. The original
schema and menu remain authoritative; only their injected representation changes.
"""
import json
from copy import deepcopy


def compact_context(context):
    result = deepcopy(context)
    schema = result['ACTION_SCHEMA']
    definitions = {}
    for variant in schema['properties']['actions']['items']['oneOf']:
        for field, value in list(variant['properties'].items()):
            if field == 'type':
                continue
            # Factor identical definitions only; future schema differences stay inline.
            if field in definitions and definitions[field] != value:
                continue
            definitions[field] = deepcopy(value)
            variant['properties'][field] = {'$ref': '#/$defs/' + field}
    schema['$defs'] = definitions
    items = result['MENU_CONTEXT']['items']
    columns = list(dict.fromkeys(key for item in items for key in item))
    # A short row omits only trailing optional fields. Non-prefix shapes use the
    # original objects, rather than silently changing missing fields into null.
    if items and all(set(item) == set(columns[:len(item)]) for item in items):
        names_are_bilingual = all(isinstance(item.get('name'), dict) and set(item['name']) == {'fr', 'en'} for item in items)
        rows = [[item[key] for key in columns[:len(item)]] for item in items]
        if names_are_bilingual:
            for row in rows:
                name = row[columns.index('name')]
                row[columns.index('name')] = [name['fr'], name['en']]
        result['MENU_CONTEXT']['items'] = {
            'columns': columns,
            'rows': rows,
            'nested_columns': {'name': ['fr', 'en']} if names_are_bilingual else {},
            'encoding': 'Each row maps to columns in order; nested_columns maps nested arrays to object keys. Short rows omit trailing optional fields. All products are included.',
        }
    return result


LEAN_NOTE = 'Exact id from MENU_CONTEXT.items (id column); the server rejects any other id.'
FOCUS_KEEP = ('id', 'category', 'slot', 'name', 'price')
FOCUS_NOTE = (' Rows outside the active category keep only id, category, slot, name and price: '
              'their tags and allergens are omitted here, not empty. For allergen or tag questions '
              'about them, say you can answer once that category is selected; never guess.')


def focus_category(context):
    """Once a category is active, shorten the rows of the other categories.

    Every product stays listed (id, category, slot, name, price), so switching category or
    adding a drink still works; only their tags/allergens/flags are left out, and the
    encoding note tells the model they are omitted rather than empty.
    """
    active = (context.get('MEAL_STATE') or {}).get('active_category')
    items = context['MENU_CONTEXT']['items']
    if not active or not isinstance(items, dict):
        return
    columns = items['columns']
    if list(columns[:len(FOCUS_KEEP)]) != list(FOCUS_KEEP):
        return  # unexpected layout: keep the full rows rather than guess
    index = columns.index('category')
    items['rows'] = [row if row[index] == active else row[:len(FOCUS_KEEP)] for row in items['rows']]
    items['encoding'] = items.get('encoding', '') + FOCUS_NOTE


def lean_messages(messages):
    """Drop context the model never needs, to save provider tokens per turn.

    Two removals, both still enforced elsewhere:
    - the 3D `asset` path of each menu item (frontend rendering only);
    - the item_id enum in ACTION_SCHEMA, which repeats every id already listed in
      MENU_CONTEXT; validate_response still rejects unknown ids server-side.
    Prompt text, history, meal state, policy and every other menu field are unchanged.
    """
    result = deepcopy(messages)
    prefix, raw = result[0]['content'].rsplit('\n', 1)
    context = json.loads(raw)
    items = context['MENU_CONTEXT']['items']
    if isinstance(items, dict) and 'asset' in items['columns']:
        index = items['columns'].index('asset')
        items['columns'].pop(index)
        for row in items['rows']:
            if len(row) > index:
                row.pop(index)
    elif isinstance(items, list):
        for item in items:
            item.pop('asset', None)
    item_id = context['ACTION_SCHEMA'].get('$defs', {}).get('item_id')
    if isinstance(item_id, dict) and 'enum' in item_id:
        context['ACTION_SCHEMA']['$defs']['item_id'] = {'type': 'string', 'description': LEAN_NOTE}
    focus_category(context)
    # Stable parts first (menu, schema), changing parts last (meal state, policy, cart), so the
    # provider's prompt cache can reuse the longest identical prefix from one turn to the next.
    order = ['MENU_CONTEXT', 'ACTION_SCHEMA']
    context = {**{k: context[k] for k in order if k in context},
               **{k: v for k, v in context.items() if k not in order}}
    result[0]['content'] = prefix + '\n' + json.dumps(context, ensure_ascii=False, separators=(',', ':'))
    return result


def compact_messages(messages):
    """Keep the exact prompt prefix, every history turn and the user message."""
    result = deepcopy(messages)
    prefix, raw = result[0]['content'].rsplit('\n', 1)
    context = compact_context(json.loads(raw))
    result[0]['content'] = prefix + '\n' + json.dumps(context, ensure_ascii=False, separators=(',', ':'))
    return result
