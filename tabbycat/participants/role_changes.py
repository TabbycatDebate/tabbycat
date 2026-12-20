from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from adjallocation.models import TeamInstitutionConflict
from adjfeedback.models import AdjudicatorFeedback
from results.models import BallotSubmission

from .models import Adjudicator, Person, Speaker, Team


@transaction.atomic
def change_role(participant, tournament, *, team=None, transfer_institution_conflicts=False):
    # Lock the parent and source role before checking history or changing either child.
    person = Person.objects.select_for_update().filter(pk=participant.pk).first()
    source = type(participant)._base_manager.select_for_update().filter(pk=participant.pk).first()
    if person is None or source is None:
        raise ValidationError(_("This participant's role has already changed."))

    to_speaker = isinstance(source, Adjudicator)
    team_id = getattr(team, 'pk', None) if to_speaker else source.team_id
    team = Team.objects.all_with_unconfirmed.select_for_update(of=('self',)).filter(
        pk=team_id, tournament=tournament,
    ).order_by('pk').first()
    if team is None or (to_speaker and source.tournament_id != tournament.pk):
        raise ValidationError(_("The participant and team must belong to this tournament."))
    if not to_speaker and source.team_id != participant.team_id:
        raise ValidationError(_("This speaker's team has changed."))

    if to_speaker:
        has_history = (
            source.debateadjudicator_set.exists() or
            source.preformedpaneladjudicator_set.exists() or
            source.adjudicatorfeedback_set.exists()
        )
    else:
        has_history = source.speakerscore_set.exists()

    if (has_history or
            BallotSubmission.objects.filter(participant_submitter=person).exists() or
            AdjudicatorFeedback.objects.filter(participant_submitter=person).exists()):
        raise ValidationError(_("This participant has competition history and cannot change roles."))

    if to_speaker:
        destination = Speaker(person_ptr=person, team=team)
    else:
        destination = Adjudicator(
            person_ptr=person, institution_id=team.institution_id, tournament=tournament,
            registration_status=team.registration_status,
        )

    if type(destination)._base_manager.filter(pk=person.pk).exists():
        raise ValidationError(_("This participant already has both roles."))

    # Save only the new child table row. Saving inherited fields would overwrite Person.
    destination.save_base(raw=True, force_insert=True)
    if to_speaker and transfer_institution_conflicts:
        institution_ids = source.adjudicatorinstitutionconflict_set.values_list('institution_id', flat=True)
        TeamInstitutionConflict.objects.bulk_create([
            TeamInstitutionConflict(team=team, institution_id=institution_id)
            for institution_id in institution_ids
        ], ignore_conflicts=True)
    source.delete(keep_parents=True)
