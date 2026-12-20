"""Versioned, value-free change summaries shared by all action log producers."""

from django.core.exceptions import ValidationError
from jsonschema import Draft7Validator

VERSION = 1
FIELDS = {
    'type': 'array', 'uniqueItems': True,
    'items': {'type': 'string', 'pattern': r'\S', 'not': {'enum': ['DELETE']}},
}
REFERENCE = {
    'type': 'object',
    'required': ['content_type', 'object_id', 'object_repr'],
    'properties': {
        'content_type': {'type': 'string', 'pattern': r'^[a-z0-9_]+\.[a-z0-9_]+$'},
        'object_id': {'type': 'integer', 'minimum': 1},
        'object_repr': {'type': 'string'},
    },
    'additionalProperties': False,
}
ITEM = {
    **REFERENCE,
    'required': [*REFERENCE['required'], 'operation'],
    'properties': {
        **REFERENCE['properties'],
        'operation': {'type': 'string', 'enum': ['created', 'updated', 'deleted']},
        'changed_fields': FIELDS,
    },
    'oneOf': [
        {'properties': {'operation': {'enum': ['deleted']}}, 'not': {'required': ['changed_fields']}},
        {'properties': {'operation': {'enum': ['created', 'updated']}}, 'required': ['changed_fields']},
    ],
}
CHANGE_DATA_SCHEMA = {
    'type': 'object',
    'required': ['version'],
    'minProperties': 2,
    'additionalProperties': False,
    'properties': {
        'version': {'type': 'integer', 'enum': [VERSION]},
        'changed_fields': FIELDS,
        'added': {'type': 'integer', 'minimum': 0},
        'deleted': {'type': 'integer', 'minimum': 0},
        'count': {'type': 'integer', 'minimum': 1},
        'items': {'type': 'array', 'minItems': 1, 'items': ITEM},
        'related_objects': {'type': 'array', 'minItems': 1, 'items': REFERENCE},
    },
}
_validator = Draft7Validator(CHANGE_DATA_SCHEMA)


def normalize_change_data(data):
    """Accept unversioned producer input and derive formset summaries from the rows."""
    if data is None:
        return None
    if isinstance(data, dict):
        data = {'version': VERSION, **data}
    error = next(_validator.iter_errors(data), None)
    if error:
        raise ValidationError({'change_data': f'{error.json_path}: {error.message}'})
    if 'items' in data:
        items = data['items']
        fields = list(dict.fromkeys(name for item in items for name in item.get('changed_fields', [])))
        if data.get('count', len(items)) != len(items) or data.get('changed_fields', fields) != fields:
            raise ValidationError({'change_data': 'Formset summary does not match its items.'})
        data['count'] = len(items)
        if fields:
            data['changed_fields'] = fields
    return data
