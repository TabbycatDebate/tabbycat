"""Versioned, value-free change summaries shared by all action log producers."""

import json

from django.core.exceptions import ValidationError
from rest_framework import serializers

VERSION = 1


class StrictSummarySerializer(serializers.Serializer):
    # Reject undeclared keys and scalar coercion before DRF converts input.

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError({'non_field_errors': ['Expected an object.']})
        for key, value in data.items():
            field = self.fields.get(key)
            if field is None:
                raise serializers.ValidationError({key: ['Unexpected property.']})
            if isinstance(field, serializers.IntegerField) and type(value) is not int:
                raise serializers.ValidationError({key: 'Expected an integer.'})
            if isinstance(field, serializers.CharField) and not isinstance(value, str):
                raise serializers.ValidationError({key: 'Expected a string.'})
        return super().to_internal_value(data)


class ChangedFields(serializers.ListField):
    child = serializers.RegexField(r'\S', trim_whitespace=False)

    def to_internal_value(self, data):
        if not isinstance(data, list) or not all(isinstance(name, str) for name in data):
            raise serializers.ValidationError('Expected a list of field names.')
        if 'DELETE' in data or len(data) != len(set(data)):
            raise serializers.ValidationError('Field names must be unique and exclude DELETE.')
        return super().to_internal_value(data)


class ActionObjectReferenceSerializer(StrictSummarySerializer):
    content_type = serializers.RegexField(r'^[a-z0-9_]+\.[a-z0-9_]+$', trim_whitespace=False)
    object_id = serializers.IntegerField(min_value=1)
    object_repr = serializers.CharField(allow_blank=True, trim_whitespace=False)


class ActionChangeItemSerializer(ActionObjectReferenceSerializer):
    operation = serializers.ChoiceField(choices=('created', 'updated', 'deleted'))
    changed_fields = ChangedFields(required=False)

    def validate(self, attrs):
        requires_fields = attrs['operation'] != 'deleted'
        if requires_fields != ('changed_fields' in attrs):
            raise serializers.ValidationError('Only created and updated rows must include changed_fields.')
        return attrs


class ActionChangeDataSerializer(StrictSummarySerializer):
    version = serializers.IntegerField(min_value=VERSION, max_value=VERSION)
    changed_fields = ChangedFields(required=False)
    added = serializers.IntegerField(min_value=0, required=False)
    deleted = serializers.IntegerField(min_value=0, required=False)
    count = serializers.IntegerField(min_value=1, required=False)
    items = ActionChangeItemSerializer(many=True, allow_empty=False, required=False)
    related_objects = ActionObjectReferenceSerializer(many=True, allow_empty=False, required=False)

    def validate(self, attrs):
        if len(attrs) == 1:
            raise serializers.ValidationError('Expected change metadata.')
        if 'items' in attrs:
            items = attrs['items']
            fields = list(dict.fromkeys(name for item in items for name in item.get('changed_fields', [])))
            if attrs.get('count', len(items)) != len(items) or attrs.get('changed_fields', fields) != fields:
                raise serializers.ValidationError('Formset summary does not match its items.')
            attrs['count'] = len(items)
            if fields:
                attrs['changed_fields'] = fields
        return attrs


def normalize_change_data(data):
    """Accept unversioned producer input and derive formset summaries from the rows."""
    if data is None:
        return None
    if isinstance(data, dict):
        data = {'version': VERSION, **data}
    serializer = ActionChangeDataSerializer(data=data)
    if not serializer.is_valid():
        raise ValidationError({'change_data': json.dumps(serializer.errors)})
    return serializer.validated_data
