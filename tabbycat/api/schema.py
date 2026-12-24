from drf_spectacular.extensions import OpenApiSerializerExtension
from drf_spectacular.openapi import AutoSchema

from actionlog.schema import ActionChangeDataSerializer, ActionChangeItemSerializer, StrictSummarySerializer, VERSION


class RelationshipUpdateSchema(AutoSchema):
    removal_examples = {
        'remove_institution_conflicts': '/institutions/1',
        'remove_team_conflicts': '/tournaments/example/teams/8',
        'remove_adjudicator_conflicts': '/tournaments/example/adjudicators/37',
        'remove_venue_constraints': '/tournaments/example/venue-categories/4',
    }

    @staticmethod
    def _exclude_removal_fields(serializer):
        if serializer is not None:
            for name in tuple(serializer.fields):
                if name.startswith('remove_'):
                    serializer.fields.pop(name)
        return serializer

    def get_request_serializer(self):
        serializer = super().get_request_serializer()
        if self.method != 'PATCH':
            return self._exclude_removal_fields(serializer)
        if serializer is not None:
            for name in getattr(serializer, 'conflict_fields', ()):
                if name in serializer.fields:
                    serializer.fields[name].help_text = 'Merges into existing conflicts.'
        return serializer

    def get_response_serializers(self):
        return self._exclude_removal_fields(super().get_response_serializers())

    def _map_serializer_field(self, field, direction, bypass_extensions=False):
        schema = super()._map_serializer_field(field, direction, bypass_extensions)
        if path := self.removal_examples.get(field.field_name):
            schema['example'] = ['https://example.com/api/v1' + path]
        return schema


class ActionSummarySchema(OpenApiSerializerExtension):
    """Add constraints from custom validation to the generated DRF components."""
    target_class = StrictSummarySerializer
    match_subclasses = True

    def map_serializer(self, auto_schema, direction):
        schema = auto_schema._map_serializer(self.target, direction, bypass_extensions=True)
        schema['additionalProperties'] = False
        properties = schema['properties']
        if 'changed_fields' in properties:
            fields = properties['changed_fields']
            fields['uniqueItems'] = True
            fields['items']['not'] = {'enum': ['DELETE']}
        if isinstance(self.target, ActionChangeDataSerializer):
            schema['minProperties'] = 2
            properties['version']['enum'] = [VERSION]
            for key in ('items', 'related_objects'):
                properties[key]['minItems'] = 1
        if isinstance(self.target, ActionChangeItemSerializer):
            # Patterns keep spectacular's enum consolidation from merging the two branches.
            schema['oneOf'] = [
                {'properties': {'operation': {'pattern': '^deleted$'}}, 'not': {'required': ['changed_fields']}},
                {'properties': {'operation': {'pattern': '^(created|updated)$'}}, 'required': ['changed_fields']},
            ]
        return schema
