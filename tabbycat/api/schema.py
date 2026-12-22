from drf_spectacular.openapi import AutoSchema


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
