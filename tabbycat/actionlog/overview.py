from django.apps import apps
from django.core.exceptions import FieldDoesNotExist

from .privacy import display_changes, display_snapshot


def field_labels(model, data):
    labels = []
    for name in data.get('changed_fields', []):
        try:
            field = model._meta.get_field(name.removesuffix('_set')) if model else None
        except FieldDoesNotExist:
            field = None
        label = getattr(field, 'verbose_name', None)
        if not label and getattr(field, 'related_model', None):
            label = field.related_model._meta.verbose_name_plural
        labels.append(str(label) if label else name.replace('_', ' '))
    return labels


def overview_changes(entry):
    """Send display text only, without raw IDs, field values or admin messages."""
    data = display_changes(entry) or {}
    model = entry.content_type.model_class() if entry.content_type_id else None
    items = []
    for item in data.get('items', []):
        try:
            item_model = apps.get_model(item['content_type'])
        except LookupError:
            item_model = None
        items.append({
            'operation': item['operation'],
            'name': item['object_repr'],
            'fields': field_labels(item_model, item),
        })
    if items:
        return {'items': items}
    return {'fields': field_labels(model, data)} if data.get('changed_fields') else {}


def overview_object(entry):
    model = entry.content_type.model if entry.content_type_id else None
    if model == 'tournament':
        return None
    snapshot = display_snapshot(entry)
    return snapshot if snapshot is not None else entry.get_content_object_display(omit_tournament=True)
