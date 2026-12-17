from django import forms
from django.utils.translation import gettext as _

from options.utils import use_team_code_names

from .models import Team


class ConfirmSpeakerDeletionForm(forms.Form):
    speaker_name = forms.CharField(label=_("Speaker's full name"), required=True)

    def __init__(self, *args, speaker=None, **kwargs):
        self.speaker = speaker
        super().__init__(*args, **kwargs)

    def clean_speaker_name(self):
        if self.cleaned_data['speaker_name'] != self.speaker.name:
            raise forms.ValidationError(
                _("You must type '%(name)s' exactly to confirm deletion.") % {'name': self.speaker.name},
            )


class AdjudicatorToSpeakerForm(forms.Form):
    team = forms.ModelChoiceField(queryset=Team.objects.none(), label=_("Destination team"))
    transfer_institution_conflicts = forms.BooleanField(
        label=_("Add the adjudicator's institution conflicts to the team"),
        required=False,
        initial=True,
    )

    def __init__(self, *args, adjudicator, tournament, user, can_edit_conflicts, **kwargs):
        super().__init__(*args, **kwargs)
        use_codes = use_team_code_names(tournament, True, user=user)
        team_name = 'code_name' if use_codes else 'long_name'
        self.fields['team'].queryset = Team.objects.all_with_unconfirmed.filter(
            tournament=tournament,
        ).select_related('institution').order_by(team_name, 'pk')

        def team_label(team):
            name = getattr(team, team_name)
            if not use_codes and team.institution and not team.use_institution_prefix:
                return _("%(team)s (%(institution)s)") % {'team': name, 'institution': team.institution.name}
            return name or _("Team %(id)s") % {'id': team.pk}

        self.fields['team'].label_from_instance = team_label

        if not adjudicator.adjudicatorinstitutionconflict_set.exists():
            del self.fields['transfer_institution_conflicts']
        elif not can_edit_conflicts:
            field = self.fields['transfer_institution_conflicts']
            field.disabled = True
            field.initial = False
            field.help_text = _("You need permission to edit team institution conflicts to use this option.")
