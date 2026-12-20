import json

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import OuterRef, Prefetch, Q, Subquery
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, override
from django.views.generic.base import TemplateView
from django_summernote.widgets import SummernoteWidget

from actionlog.mixins import LogActionMixin
from actionlog.models import ActionLogEntry
from notifications.models import BulkNotification, ParticipantWebPushDevice
from notifications.views import RoleColumnMixin, RoundTemplateEmailCreateView
from participants.models import Speaker
from results.models import BallotSubmission
from tournaments.mixins import (CurrentRoundMixin, OptionalAssistantTournamentPageMixin,
                                PublicTournamentPageMixin, RoundMixin, TournamentMixin)
from tournaments.models import Round
from users.permissions import Permission
from utils.misc import redirect_round, reverse_tournament
from utils.mixins import AdministratorMixin
from utils.views import ModelFormSetView, PostOnlyRedirectView

from .models import Motion, RoundMotion
from .statistics import MotionBPStatsCalculator, MotionTwoTeamStatsCalculator, RoundMotionBPStatsCalculator, RoundMotionTwoTeamStatsCalculator


class PublicMotionsView(PublicTournamentPageMixin, TemplateView):
    public_page_preference = 'public_motions'
    template_name = 'public_motions.html'

    def get_context_data(self, **kwargs):
        order_by = 'seq' if self.tournament.pref('public_motions_order') == 'forward' else '-seq'

        # Sequence numbers span independent breaks, so each category needs
        # its own current-round cutoff.
        filter_q = Q(motions_status=Round.MotionsStatus.MOTIONS_RELEASED) | Q(completed=True)
        filter_q |= Q(stage=Round.Stage.PRELIMINARY, seq__lte=self.tournament.current_round_seq_limit)
        for round in self.tournament.current_rounds:
            if round.is_break_round:
                filter_q |= Q(stage=Round.Stage.ELIMINATION, break_category_id=round.break_category_id, seq__lte=round.seq)

        kwargs['rounds'] = self.tournament.round_set.filter(filter_q).order_by(
                order_by).prefetch_related(Prefetch('roundmotion_set',
                    queryset=RoundMotion.objects.order_by('seq').select_related('motion')))
        return super().get_context_data(**kwargs)


class EditMotionsView(AdministratorMixin, LogActionMixin, RoundMixin, ModelFormSetView):
    # Django doesn't have a class-based view for formsets, so this implements
    # the form processing analogously to FormView, with less decomposition.
    view_permission = Permission.VIEW_MOTION
    edit_permission = Permission.EDIT_MOTION
    template_name = 'motions_edit.html'
    action_log_type = ActionLogEntry.ActionType.MOTION_EDIT
    formset_model = Motion

    def get_formset_factory_kwargs(self):
        excludes = ['tournament', 'rounds', 'round', 'id']

        nexisting = self.get_formset_queryset().count()
        if self.tournament.pref('enable_motions'):
            delete = True
            extra = max(3 - nexisting, 0)
        else:
            excludes.append('seq')
            extra = max(1 - nexisting, 0)
            delete = nexisting > 1  # if there's more than one, allow deletion

        return {'can_delete': delete, 'exclude': excludes, 'extra': extra, 'widgets': {'info_slide': SummernoteWidget(attrs={'height': 150, 'class': 'form-summernote'})}}

    def get_formset_kwargs(self):
        nexisting = self.get_formset_queryset().count()
        nmotions = 3 if self.tournament.pref('enable_motions') else 1
        initial = [{'seq': i} for i in range(nexisting+1, nmotions+1)]
        return {'initial': initial}

    def get_formset_queryset(self):
        roundmotions = self.round.roundmotion_set.filter(motion=OuterRef('pk'))
        return self.round.motion_set.all().order_by(Subquery(roundmotions.values('seq')[:1]))

    def log_formset_changes(self, changes):
        for obj, item in changes:
            action = self.action_log_type
            if isinstance(obj, Motion):
                if item['operation'] == 'deleted':
                    action = ActionLogEntry.ActionType.MOTION_DELETE
                item['object_repr'] = obj.reference
            else:
                # Copying a motion edits the round association, not the motion.
                obj = obj.motion
            self.log_action(type=action, content_object=obj, change_data={'items': [item]})

    def save_formset(self, formset):
        motions = formset.save(commit=False)
        for motion in motions:
            motion.created = motion.pk is None
            motion.tournament = self.tournament
            motion.save()

        for motion in formset.deleted_objects:
            motion.delete()

        if len(motions) == 1 and motions[0].created:
            BallotSubmission.objects.filter(debate__round=self.round, motion__isnull=True).update(motion=motions[0])

        for i, motion in enumerate(motions, start=1):
            if not motion.created:  # Do not re-create associated RoundMotion if merely modifying
                continue

            RoundMotion(motion=motion, round=self.round, seq=i).save()

        return self.show_message(len(motions), len(formset.deleted_objects))

    def show_message(self, count, deleted):
        if not self.tournament.pref('enable_motions') and count == 1:
            messages.success(self.request, _("The motion has been saved."))
        elif count > 0:
            messages.success(self.request, ngettext("%(count)d motion has been saved.",
                "%(count)d motions have been saved.", count) % {'count': count})

        if deleted > 0:
            messages.success(self.request, ngettext("%(count)d motion has been deleted.",
                "%(count)d motions have been deleted.", deleted) % {'count': deleted})

        return redirect_round('draw-display', self.round)


class CopyMotionsView(EditMotionsView):
    formset_model = RoundMotion

    def get_formset_queryset(self):
        return self.round.roundmotion_set.all()

    def save_formset(self, formset):
        motions = formset.save(commit=False)
        for i, motion in enumerate(motions, start=1):
            if not self.tournament.pref('enable_motions'):
                motion.seq = i
            motion.round = self.round
            motion.save()

        for rm in formset.deleted_objects:
            rm.delete()

        return self.show_message(len(motions), len(formset.deleted_objects))


class CopyPreviousMotionsView(AdministratorMixin, LogActionMixin, RoundMixin, PostOnlyRedirectView):
    round_redirect_pattern_name = 'draw-display'
    action_log_type = ActionLogEntry.ActionType.MOTION_EDIT

    def post(self, request, *args, **kwargs):
        if self.round.prev is None:
            messages.error(self.request, _("Motions cannot be copied to the first round."))
            return super().post(request, *args, **kwargs)

        self.round.roundmotion_set.all().delete()
        motions = self.round.prev.roundmotion_set.select_related('motion')
        new_motions = []

        for motion in motions:
            new_motions.append(RoundMotion(motion=motion.motion, seq=motion.seq, round=self.round))
            self.log_action(content_object=motion.motion)

        RoundMotion.objects.bulk_create(new_motions)
        messages.success(request, ngettext(
            "Reused the motion from the previous round.",
            "Reused the %(count)d motions from the previous round.",
            len(new_motions)) % {'count': len(new_motions)})
        return super().post(request, *args, **kwargs)


class BaseReleaseMotionsView(AdministratorMixin, LogActionMixin, RoundMixin, PostOnlyRedirectView):

    round_redirect_pattern_name = 'draw-display'

    def post(self, request, *args, **kwargs):
        round = self.round
        round.motions_status = self.motions_status
        round.save()
        self.log_action()

        if self.motions_status == Round.MotionsStatus.MOTIONS_RELEASED and settings.ENABLE_PUSH_NOTIFICATIONS:
            transaction.on_commit(self.send_push_notifications, robust=True)

        messages.success(request, self.message_text)
        return super().post(request, *args, **kwargs)

    def send_push_notifications(self):
        n_motions = self.round.motion_set.count()
        notification_title = _("%(tournament)s - %(round)s") % {'tournament': self.tournament.short_name, 'round': self.round.name}
        for device in ParticipantWebPushDevice.objects.filter(tournament=self.tournament):
            with override(device.language or 'en'):
                device.send_message(
                    message=json.dumps({
                        "title": notification_title,
                        "message": ngettext("The motion has been released.", "The motions have been released.", n_motions),
                        "url": self.request.build_absolute_uri(reverse_tournament('motions-public', self.tournament)),
                    }),
                )


class ReleaseMotionsView(BaseReleaseMotionsView):
    edit_permission = Permission.RELEASE_MOTION

    action_log_type = ActionLogEntry.ActionType.MOTIONS_RELEASE
    motions_status = Round.MotionsStatus.MOTIONS_RELEASED

    @property
    def message_text(self):
        return ngettext("Released the motion.", "Released the motions.", self.round.motion_set.count())

    def post(self, request, *args, **kwargs):
        preparation_time = self.tournament.pref('preparation_time')

        if preparation_time > -1:
            self.round.starts_at = timezone.now() + timezone.timedelta(minutes=preparation_time)
            self.round.save()

        return super().post(request, *args, **kwargs)


class UnreleaseMotionsView(BaseReleaseMotionsView):

    action_log_type = ActionLogEntry.ActionType.MOTIONS_UNRELEASE
    motions_status = Round.MotionsStatus.NOT_RELEASED

    @property
    def message_text(self):
        return ngettext("Unreleased the motion.", "Unreleased the motions.", self.round.motion_set.count())


class ReleaseInfoSlidesView(BaseReleaseMotionsView):
    edit_permission = Permission.RELEASE_MOTION

    action_log_type = ActionLogEntry.ActionType.INFO_SLIDE_RELEASE
    motions_status = Round.MotionsStatus.INFO_SLIDES_RELEASED

    @property
    def message_text(self):
        return ngettext("Released the info-slide.", "Released the info-slides.", self.round.motion_set.count())


class BaseDisplayMotionsView(RoundMixin, TemplateView):

    template_name = 'show.html'

    def get_context_data(self, **kwargs):
        kwargs['motions'] = self.round.roundmotion_set.select_related('motion').order_by('seq')
        kwargs['motions_length'] = sum(len(i.motion.text) for i in kwargs['motions'])
        kwargs['infos'] = self.round.roundmotion_set.select_related('motion').exclude(motion__info_slide="").order_by('seq')
        kwargs['infos_length'] = sum(len(i.motion.info_slide) for i in kwargs['infos'])
        return super().get_context_data(**kwargs)


class AdminDisplayMotionsView(AdministratorMixin, BaseDisplayMotionsView):
    view_permission = Permission.DISPLAY_MOTION


class AssistantDisplayMotionsView(CurrentRoundMixin, OptionalAssistantTournamentPageMixin, BaseDisplayMotionsView):
    assistant_page_permissions = ['all_areas']


class EmailMotionReleaseView(RoleColumnMixin, RoundTemplateEmailCreateView):
    page_subtitle = _("Round Motions")

    event = BulkNotification.EventType.MOTIONS
    subject_template = 'motion_email_subject'
    message_template = 'motion_email_message'

    round_redirect_pattern_name = 'draw-display'
    template_variables = RoundTemplateEmailCreateView.template_variables + [
        ("ROUND", gettext_lazy("round name")),
        ("MOTIONS", gettext_lazy("list of released motions")),
    ]

    def get_default_send_queryset(self):
        return Speaker.objects.filter(team__round_availabilities__round=self.round, email__isnull=False).exclude(email__exact="")


class BaseMotionStatisticsView(TournamentMixin, TemplateView):
    template_name = 'motion_statistics.html'
    page_title = gettext_lazy("Motion Statistics")
    page_emoji = '💭'

    for_public = False

    def get_context_data(self, **kwargs):
        kwargs['statistics'] = self.get_statistics()
        kwargs['type'] = self.stats_type
        kwargs['for_public'] = self.for_public
        kwargs['stage'] = {'PRELIM': Round.Stage.PRELIMINARY, 'ELIM': Round.Stage.ELIMINATION}
        return super().get_context_data(**kwargs)

    def get_statistics(self, *args, **kwargs):
        if self.tournament.pref('teams_in_debate') == 2:
            return self.two_team_statistics_generator(self.tournament, *args, **kwargs)
        elif self.tournament.pref('teams_in_debate') == 4 and not self.tournament.pref('margin_includes_dissenters'):
            return self.bp_statistics_generator(self.tournament, *args, **kwargs)


class RoundMotionStatisticsView(BaseMotionStatisticsView):
    stats_type = "round"
    two_team_statistics_generator = RoundMotionTwoTeamStatsCalculator
    bp_statistics_generator = RoundMotionBPStatsCalculator


class GlobalMotionStatisticsView(BaseMotionStatisticsView):
    stats_type = "global"
    two_team_statistics_generator = MotionTwoTeamStatsCalculator
    bp_statistics_generator = MotionBPStatsCalculator


class BasePublicMotionStatisticsView(PublicTournamentPageMixin):
    """Base class for public motion tabs

    Motion context provided in subclasses."""
    public_page_preference = 'motion_tab_released'
    cache_timeout = settings.TAB_PAGES_CACHE_TIMEOUT
    for_public = True


class AdminRoundMotionStatisticsView(AdministratorMixin, RoundMotionStatisticsView):
    view_permission = Permission.VIEW_MOTIONSTAB


class AdminGlobalMotionStatisticsView(AdministratorMixin, GlobalMotionStatisticsView):
    view_permission = Permission.VIEW_MOTIONSTAB


class PublicRoundMotionStatisticsView(BasePublicMotionStatisticsView, RoundMotionStatisticsView):
    pass


class PublicGlobalMotionStatisticsView(BasePublicMotionStatisticsView, GlobalMotionStatisticsView):
    pass
