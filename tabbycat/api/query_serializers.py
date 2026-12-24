from django.db.models import TextChoices
from rest_framework import serializers

from actionlog.models import ActionLogEntry
from breakqual.models import BreakCategory
from participants.models import Adjudicator, Region, SpeakerCategory
from standings.speakers import SpeakerStandingsGenerator
from standings.teams import TeamStandingsGenerator
from tournaments.models import Round

from . import fields


class ActionLogParamsSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=ActionLogEntry.ActionType.choices, required=False)
    agent = serializers.ChoiceField(choices=ActionLogEntry.Agent.choices, required=False)
    user = serializers.IntegerField(min_value=1, required=False, help_text="User ID.")
    round = fields.TournamentSlugRelatedField(
        slug_field='seq', queryset=Round.objects, required=False, help_text="Round sequence number.")
    content_type = serializers.RegexField(r'^[a-z0-9_]+\.[a-z0-9_]+$', required=False,
        help_text="Object type in app.model format, e.g. venues.venue.")
    since = serializers.DateTimeField(required=False, help_text="Include actions at or after this ISO 8601 timestamp.")
    until = serializers.DateTimeField(required=False, help_text="Exclude actions at or after this ISO 8601 timestamp.")
    ordering = serializers.ChoiceField(choices=['timestamp', '-timestamp'], default='timestamp',
        help_text="Oldest first by default. Use -timestamp for newest first. Ties follow entry ID in the same direction.")

    def validate(self, attrs):
        if 'since' in attrs and 'until' in attrs and attrs['since'] >= attrs['until']:
            raise serializers.ValidationError({'until': 'Must be later than since.'})
        return attrs


class InstitutionParamsSerializer(serializers.Serializer):
    region = serializers.SlugRelatedField(
        queryset=Region.objects,
        slug_field='name',
        required=False,
    )


class AdjudicatorParamsSerializer(serializers.Serializer):
    vars()['break'] = serializers.BooleanField(required=False)


class StandingsParamsSerializer(serializers.Serializer):
    round = fields.TournamentSlugRelatedField(
        slug_field='seq', queryset=Round.objects, required=False,
    )


class SpeakerStandingsParamsSerializer(serializers.Serializer):
    metrics = fields.CharacterSeparatedField(separator=",",
        child=serializers.ChoiceField(choices=SpeakerStandingsGenerator.get_metric_choices()),
        required=False, allow_null=True)
    extra_metrics = fields.CharacterSeparatedField(
        separator=",",
        child=serializers.ChoiceField(choices=SpeakerStandingsGenerator.get_metric_choices(ranked_only=False, for_extra=True)), required=False, allow_null=True)
    category = fields.TournamentPrimaryKeyRelatedField(queryset=SpeakerCategory.objects, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Score criterion metrics are per-tournament, so aren't in the static
        # choices declared above; add this tournament's to the child fields.
        tournament = self.context.get('tournament')
        if tournament is None:
            return

        for name, ranked_only, for_extra in [
            ('metrics', True, False),
            ('extra_metrics', False, True),
        ]:
            self.fields[name].child.choices = SpeakerStandingsGenerator.get_metric_choices(
                ranked_only=ranked_only, for_extra=for_extra, tournament=tournament)


class TeamStandingsParamsSerializer(serializers.Serializer):
    metrics = fields.CharacterSeparatedField(separator=",",
        child=serializers.ChoiceField(choices=TeamStandingsGenerator.get_metric_choices()),
        required=False, allow_null=True)
    extra_metrics = fields.CharacterSeparatedField(
        separator=",",
        child=serializers.ChoiceField(choices=TeamStandingsGenerator.get_metric_choices(ranked_only=False, for_extra=True)), required=False, allow_null=True)
    category = fields.TournamentPrimaryKeyRelatedField(queryset=BreakCategory.objects, required=False)


class SpeakerRoundStandingsRoundsParamsSerializer(serializers.Serializer):
    ghost = serializers.BooleanField(default=False)
    replies = serializers.BooleanField(default=False)
    substantive = serializers.BooleanField(default=True)


class BallotParamsSerializer(serializers.Serializer):
    confirmed = serializers.BooleanField(required=False, allow_null=True)


class FeedbackQuestionParamsSerializer(serializers.Serializer):
    from_adj = serializers.BooleanField(required=False)
    from_team = serializers.BooleanField(required=False)


class FeedbackParamsSerializer(serializers.Serializer):
    class SourceType(TextChoices):
        ADJ = 'adjudicator', 'Adjudicator'
        TEAM = 'team', 'Team'

    source_type = serializers.ChoiceField(choices=SourceType.choices, required=False)
    source = serializers.IntegerField(required=False)
    round = fields.TournamentSlugRelatedField(
        slug_field='seq', queryset=Round.objects, required=False,
    )
    target = fields.TournamentPrimaryKeyRelatedField(queryset=Adjudicator.objects, required=False)


class AvailabilitiesParamsSerializer(serializers.Serializer):
    adjudicators = serializers.BooleanField(default=False)
    teams = serializers.BooleanField(default=False)
    venues = serializers.BooleanField(default=False)
