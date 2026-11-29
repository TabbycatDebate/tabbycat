import logging
from datetime import timedelta
from typing import Union

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Count, F, Prefetch, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from draw.types import DebateSide
from participants.models import Person
from utils.managers import LookupByNameFieldsMixin
from utils.models import UniqueConstraint

logger = logging.getLogger(__name__)


PROHIBITED_TOURNAMENT_SLUGS = [
    'jet', 'database', 'admin', 'accounts', 'summernote',  # System
    'start', 'create', 'load-demo', # Setup Wizards
    'tournament', 'notifications', 'archive', 'api', # Cross-Tournament app's view roots
    'favicon.ico', 'robots.txt', 'navigatorPush.service.js' # Files that must be at top level
    '__debug__', 'static', 'style', 'i18n', 'jsi18n']  # Misc


def validate_tournament_slug(value):
    if value in PROHIBITED_TOURNAMENT_SLUGS:
        raise ValidationError(_("You can't use this as a tournament slug, "
            "because it's reserved for a Tabbycat system URL. Please try "
            "another one."))


TOURNAMENT_LIFETIME_DAYS = 183  # ~6 months


def default_expires_at():
    return timezone.now() + timedelta(days=TOURNAMENT_LIFETIME_DAYS)


class Tournament(models.Model):
    tenant = models.ForeignKey('tenants.Tenant', on_delete=models.CASCADE,
        null=True, blank=True, verbose_name=_("tenant"))
    name = models.CharField(max_length=100,
        verbose_name=_("name"),
        help_text=_("The full name, e.g. \"Australasian Intervarsity Debating Championships 2016\""))
    short_name = models.CharField(max_length=25, blank=True, default="",
        verbose_name=_("short name"),
        help_text=_("The name used in the menu, e.g. \"Australs 2016\""))
    seq = models.IntegerField(blank=True, null=True,
        verbose_name=_("sequence number"),
        help_text=_("A number that determines the relative order in which tournaments are displayed on the homepage."))
    slug = models.SlugField(validators=[validate_tournament_slug],
        verbose_name=_("slug"),
        help_text=_("The sub-URL of the tournament, cannot have spaces, e.g. \"australs2016\""))
    active = models.BooleanField(verbose_name=_("active"), default=True)
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True,
        verbose_name=_("created at"))
    expires_at = models.DateTimeField(default=default_expires_at, null=True, blank=True,
        verbose_name=_("expires at"),
        help_text=_("Tournament is automatically deactivated after this date (default: 6 months after creation)."))

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'slug'], name='unique_tenant_slug'),
            models.UniqueConstraint(
                fields=['tenant', 'name'],
                condition=models.Q(tenant__isnull=False),
                name='unique_tenant_tournament_name',
            ),
        ]
        verbose_name = _('tournament')
        verbose_name_plural = _('tournaments')
        ordering = ['seq']

    def __init__(self, *args, **kwargs):
        self._prefs = {}
        return super().__init__(*args, **kwargs)

    def __str__(self):
        if self.short_name:
            return str(self.short_name)
        else:
            return str(self.name)

    # --------------------------------------------------------------------------
    # Properties related to preferences
    # --------------------------------------------------------------------------

    def pref(self, name):
        """Keep a record in this instance, to avoid hitting the cache
        unnecessarily. Note that this means that, if a tournament preference is
        changed, an instance of the Tournament (Python) object that has already
        queries that preference value won't pick up on the change."""
        try:
            return self._prefs[name]
        except KeyError:
            self._prefs[name] = self.preferences.get_by_name(name)
            return self._prefs[name]

    @property
    def sides(self) -> Union[list[DebateSide], list[int]]:
        """Returns a list of side codes."""
        option = self.pref('teams_in_debate')
        if option == 2:
            return [DebateSide.AFF, DebateSide.NEG]
        elif option == 4:
            return [DebateSide.OG, DebateSide.OO, DebateSide.CG, DebateSide.CO]
        else:
            return list(range(option))

    @property
    def last_substantive_position(self):
        """Returns the number of substantive speakers."""
        return self.pref('substantive_speakers')

    @property
    def reply_position(self):
        """If there is a reply position, returns one more than the number of
        substantive speakers. If there is no reply position, returns None."""
        if self.pref('reply_scores_enabled'):
            return self.pref('substantive_speakers') + 1
        else:
            return None

    @property
    def positions(self):
        """Guaranteed to be consecutive numbers starting at one. Includes the
        reply speaker."""
        speaker_positions = 1 + self.pref('substantive_speakers')
        if self.pref('reply_scores_enabled') is True:
            speaker_positions = speaker_positions + 1
        return list(range(1, speaker_positions))

    def ballots_per_debate(self, stage):
        """Returns the 'ballots per debate' setting for the stage of the
        tournament given. Callers can use this to avoid querying the round's
        tournament repeatedly."""
        if stage == Round.Stage.PRELIMINARY:
            return self.pref('ballots_per_debate_prelim')
        elif stage == Round.Stage.ELIMINATION:
            return self.pref('ballots_per_debate_elim')
        else:
            raise ValueError("Unrecognized stage: %r" % (stage,))

    def integer_scores(self, stage):
        """Returns True if all total speaker scores will be integers, at least
        according to tournament preferences. Callers should still check that
        the value in question is in fact an integer before casting."""
        if self.ballots_per_debate(stage) == 'per-adj':
            return False
        if not self.pref('score_step').as_integer_ratio()[1] == 1:
            return False
        if (self.pref('reply_scores_enabled') and
                not self.pref('reply_score_step').as_integer_ratio()[1] == 1):
            return False
        return True

    # --------------------------------------------------------------------------
    # Permalinks
    # --------------------------------------------------------------------------

    def get_absolute_url(self):
        return reverse('tournament-admin-home', kwargs={'tournament_slug': self.slug})

    def get_public_url(self):
        return 'tournaments-public-index', (), {'tournament_slug': self.slug}

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        if is_new and self.tenant:
            from tenants.limits import TenantLimitEnforcer, TenantLimitExceeded
            TenantLimitEnforcer.check_tournament_limit(self.tenant)
        super().save(*args, **kwargs)

    # --------------------------------------------------------------------------
    # Convenience querysets
    # --------------------------------------------------------------------------

    @property
    def relevant_adjudicators(self):
        """Convenience property for retrieving adjudicators relevant to the tournament.
        Returns a QuerySet."""
        return self.adjudicator_set.all()

    @property
    def relevant_venues(self):
        """Convenience property for retrieving venues relevant to the tournament.
        Returns a QuerySet."""
        return self.venue_set.all()

    @property
    def participants(self):
        """Convenience function for retrieving all participants. Returns a QuerySet."""
        return Person.objects.filter(Q(adjudicator__tournament=self) | Q(speaker__team__tournament=self))

    def prelim_rounds(self, before=None, until=None):
        """Convenience function for retrieving preliminary rounds. Returns a QuerySet."""
        qs = self.round_set.filter(stage=Round.Stage.PRELIMINARY)
        if until:
            qs = qs.filter(seq__lte=until.seq)
        if before:
            qs = qs.filter(seq__lt=before.seq)
        return qs

    def break_rounds(self):
        """Convenience function for retrieving break rounds. Returns a QuerySet."""
        return self.round_set.filter(stage=Round.Stage.ELIMINATION)

    def rounds_for_nav(self):
        """Returns a Round QuerySet suitable for the admin nav bar.
        This annotates the QuerySet with information used to determine bubble
        colours in the admin nav bar."""

        rounds = self.round_set.order_by('-stage', 'seq').annotate(
            Count('motion'), Count('debate'),
        ).select_related('break_category')
        categories_where_current_found = []
        prelim_anchor_group = None

        # Do this in bulk for performance. This should be kept consistent with
        # Round.is_current and Tournament.current_rounds.
        for r in rounds:
            if r.completed:
                r._is_current = False
            elif not r.is_break_round:
                if not r.completed and prelim_anchor_group is None:
                    prelim_anchor_group = r.schedule_group
                r._is_current = (
                    not r.completed and prelim_anchor_group is not None and r.schedule_group == prelim_anchor_group
                )
            elif r.debate__count > 0 and r.break_category not in categories_where_current_found:
                categories_where_current_found.append(r.break_category)
                r._is_current = True
            else:
                r._is_current = False

        return rounds

    @cached_property
    def adj_feedback_questions(self):
        from adjfeedback.models import AdjudicatorFeedbackQuestion
        return AdjudicatorFeedbackQuestion.objects.filter(tournament=self).order_by("seq")

    def break_categories_nongeneral(self):
        return self.breakcategory_set.exclude(is_general=True)

    # --------------------------------------------------------------------------
    # Cached
    # --------------------------------------------------------------------------

    @cached_property
    def rounds_with_released_results(self):
        if self.pref('all_results_released'):
            return self.round_set.all()
        else:
            return self.round_set.filter(completed=True, silent=False)

    @cached_property
    def current_round(self):
        current = self.round_set.filter(completed=False).order_by('seq').first()
        if current is None:
            return self.round_set.order_by('seq').last()
        return current

    @cached_property
    def current_round_seq_limit(self):
        """Largest `seq` among `current_rounds` (for eligibility filters when parallel
        preliminary panels use different sequence numbers), falling back to
        `current_round` when no rounds are current."""
        crs = self.current_rounds
        if crs:
            return max(r.seq for r in crs)
        # Keep completed rounds eligible after the tournament ends and while
        # waiting for the first elimination draw to be created.
        current = self.current_round
        return current.seq if current is not None else 0

    @cached_property
    def current_rounds(self):
        """List of all current rounds with existent draws. If a preliminary
        round is the earliest non-completed round, then every incomplete preliminary
        round in the same `schedule_group` as that round is current (parallel panels).
        If all preliminary rounds are completed, then the earliest
        non-completed round with an existent draw in each category is a current
        round, and they're listed in the `seq` order of the break categories.

        This should be kept consistent with Tournament.rounds_for_nav and
        Round.is_current."""

        # For something this complicated it's easier just to get the entire
        # round set from the database, and process it in Python.
        rounds = getattr(self, 'current_round_set',
            self.round_set.filter(completed=False).annotate(Count('debate')).order_by('seq'))
        rounds_list = list(rounds)
        prelims = [r for r in rounds_list if not r.is_break_round]
        if prelims:
            anchor = min(prelims, key=lambda r: r.seq)
            sg = anchor.schedule_group
            return [r for r in prelims if r.schedule_group == sg]

        current_elim_rounds = {}
        for r in rounds_list:
            if r.debate__count > 0:
                current_elim_rounds.setdefault(r.break_category_id, r)
        return [
            current_elim_rounds.get(category.pk)
            for category in self.breakcategory_set.order_by('seq')  # Order by break, then seq
            if category.pk in current_elim_rounds
        ]

    @cached_property
    def billable_teams(self):
        return self.team_set.count()

    @cached_property
    def public_draws_available(self):
        """Returns True if draws are available for public viewing. Used in
        public navigation menus."""
        return any(r.draw_released_for_public for r in self.current_rounds)


class RoundManager(LookupByNameFieldsMixin, models.Manager):
    use_for_related_fields = True
    name_fields = ['name', 'abbreviation']

    def get_queryset(self):
        return super().get_queryset().select_related('tournament').order_by('seq')


class Round(models.Model):

    class DrawType(models.TextChoices):
        RANDOM = 'R', _('Random')
        MANUAL = 'M', _('Manual')
        ROUNDROBIN = 'D', _('Round-robin')
        POWERPAIRED = 'P', _('Power-paired')
        ELIMINATION = 'E', _('Elimination')
        SEEDED = 'S', _('Seeded')

    class Stage(models.TextChoices):
        PRELIMINARY = 'P', _('Preliminary')
        ELIMINATION = 'E', _('Elimination')

    class Status(models.TextChoices):
        NONE = 'N', _('None')
        DRAFT = 'D', _('Draft')
        CONFIRMED = 'C', _('Confirmed')
        TEAMS_RELEASED = 'T', _('Teams released')
        RELEASED = 'R', _('Released')

    class MotionsStatus(models.TextChoices):
        NOT_RELEASED = 'N', _('Not released')
        INFO_SLIDES_RELEASED = 'I', _('Info-slides released')
        MOTIONS_RELEASED = 'M', _('Motions released')

    objects = RoundManager()

    tournament = models.ForeignKey(Tournament, models.CASCADE, verbose_name=_("tournament"))
    seq = models.PositiveIntegerField(verbose_name=_("sequence number"),
        help_text=_("A number that determines the order of the round, should count consecutively from 1 for the first round"))
    schedule_group = models.PositiveIntegerField(
        verbose_name=_("schedule group"),
        help_text=_("Rounds in the same schedule slot (e.g. parallel panels A/B) share this value. "
            "Defaults to the sequence number when each slot has only one round."))
    completed = models.BooleanField(default=False,
        verbose_name=_("completed"),
        help_text=_("True if the round is over, which normally means all results have been entered and confirmed"))

    name = models.CharField(max_length=40, verbose_name=_("name"), help_text=_("e.g. \"Round 1\""))
    abbreviation = models.CharField(max_length=10, verbose_name=_("abbreviation"), help_text=_("e.g. \"R1\""))
    stage = models.CharField(max_length=1, choices=Stage.choices, default=Stage.PRELIMINARY,
        verbose_name=_("stage"),
        help_text=_("Preliminary = inrounds, elimination = outrounds"))
    draw_type = models.CharField(max_length=1, choices=DrawType.choices,
        verbose_name=_("draw type"),
        help_text=_("Which draw method to use"))
    # cascade to avoid break rounds without break categories
    break_category = models.ForeignKey('breakqual.BreakCategory', models.CASCADE, blank=True, null=True,
        verbose_name=_("break category"),
        help_text=_("If elimination round, which break category"))

    draw_status = models.CharField(max_length=1, choices=Status.choices, default=Status.NONE,
        verbose_name=_("draw status"),
        help_text=_("The status of this round's draw"))

    feedback_weight = models.FloatField(default=0,
        verbose_name=_("feedback weight"),
        # Translator: xgettext:no-python-format
        help_text=_("The extent to which each adjudicator's overall score depends on feedback vs their base score. At 0, it is 100% drawn from their base score, at 1 it is 100% drawn from feedback."))
    silent = models.BooleanField(default=False,
        # Translators: A silent round is a round for which results are not disclosed once the round is over.
        verbose_name=_("silent"),
        help_text=_("If marked silent, information about this round (such as its results) will not be shown publicly."))
    motions_status = models.CharField(max_length=1, choices=MotionsStatus.choices, default=MotionsStatus.NOT_RELEASED,
        verbose_name=_("motions status"),
        help_text=_("The release status of motions for this round"))
    starts_at = models.DateTimeField(verbose_name=_("starts at"), blank=True, null=True)

    weight = models.IntegerField(default=1,
        verbose_name=_("weight"),
        help_text=_("A factor for the points received in the round. For example, if 2, all points are doubled."))

    class Meta:
        constraints = [UniqueConstraint(fields=['tournament', 'seq'])]
        verbose_name = _('round')
        verbose_name_plural = _('rounds')
        ordering = ['tournament', 'seq']

    def __str__(self):
        return "[%s] %s" % (self.tournament, self.name)

    def clean(self):
        errors = {
            'break_category': [],
        }

        # Draw type must be consistent with stage
        if (self.stage == Round.Stage.ELIMINATION) != (self.draw_type == Round.DrawType.ELIMINATION):
            errors['draw_type'] = [ValidationError(_("The \"Elimination\" draw type is only for elimination rounds, where it is mandatory."))]

        # Break rounds must have a break category
        if (self.stage == Round.Stage.ELIMINATION) == (self.break_category is None):
            errors['break_category'].append(ValidationError(_("An elimination round must have a break category and preliminary round must not.")))

        if self.break_category and self.break_category.tournament_id != self.tournament_id:
            errors['break_category'].append(ValidationError(_("Break category must be for the same tournament.")))

        if any(len(v) > 0 for v in errors.values()):
            raise ValidationError({k: v for k, v in errors.items() if len(v) > 0})

    def save(self, *args, **kwargs):
        if self.schedule_group is None:
            self.schedule_group = self.seq
        super().save(*args, **kwargs)

    # --------------------------------------------------------------------------
    # Checks for potential errors
    # --------------------------------------------------------------------------

    @cached_property
    def duplicate_panellists(self):
        """Returns a QuerySet of adjudicators who are allocated twice in the round."""
        from participants.models import Adjudicator
        return Adjudicator.objects.filter(debateadjudicator__debate__round=self).annotate(
                Count('debateadjudicator')).filter(debateadjudicator__count__gt=1)

    @cached_property
    def duplicate_venues(self):
        """Returns a QuerySet of venues that are allocated twice in the round."""
        from venues.models import Venue
        return Venue.objects.filter(debate__round=self).annotate(Count('debate')).filter(
                debate__count__gt=1)

    @cached_property
    def duplicate_team_names(self):
        """Returns a list of names of those teams allocated twice in the round."""
        from participants.models import Team
        return Team.objects.filter(debateteam__debate__round=self).annotate(
            Count('debateteam')).filter(debateteam__count__gt=1).values_list('short_name', flat=True)

    @cached_property
    def num_debates_without_chair(self):
        """Returns the number of debates in the round that lack a chair, or have
        more than one chair."""
        from adjallocation.models import DebateAdjudicator
        debates_in_round = self.debate_set.exclude(debateteam__side=DebateSide.BYE.value).count()
        debates_with_one_chair = self.debate_set.filter(debateadjudicator__type=DebateAdjudicator.TYPE_CHAIR).annotate(
                num_chairs=Count('debateadjudicator')).filter(num_chairs=1).count()
        return debates_in_round - debates_with_one_chair

    @cached_property
    def num_debates_with_even_panel(self):
        """Returns the number of debates in the round, in which there are a
        positive and even number of voting judges."""
        from adjallocation.models import DebateAdjudicator
        debateadj_filter = ~Q(debateadjudicator__type=DebateAdjudicator.TYPE_TRAINEE)
        debates_with_even_panel = self.debate_set.annotate(
            panellists=Count('debateadjudicator', filter=debateadj_filter),
            odd_panellists=Count('debateadjudicator', filter=debateadj_filter) % 2,
        ).filter(panellists__gt=0, odd_panellists=0).count()
        return debates_with_even_panel

    @cached_property
    def num_debates_without_venue(self):
        return self.debate_set.filter(venue__isnull=True).exclude(debateteam__side=DebateSide.BYE.value).count()

    @cached_property
    def num_debates_with_sides_unconfirmed(self):
        return self.debate_set.filter(sides_confirmed=False).count()

    @cached_property
    def unavailable_adjudicators_allocated(self):
        """Returns the number of adjudicators who are allocated but not available."""
        from participants.models import Adjudicator
        return Adjudicator.objects.filter(debateadjudicator__debate__round=self).exclude(
            round_availabilities__round=self)

    @cached_property
    def num_available_adjudicators_not_allocated(self):
        """Returns the number of adjudicators who are available but not allocated."""
        from participants.models import Adjudicator
        return Adjudicator.objects.exclude(debateadjudicator__debate__round=self).filter(
            round_availabilities__round=self).count()

    # --------------------------------------------------------------------------
    # Draw retrieval methods
    # --------------------------------------------------------------------------

    def debate_set_with_prefetches(self, filter_args=[], filter_kwargs={}, ordering=(F('venue__name').asc(nulls_last=True),),
            teams=True, adjudicators=True, speakers=True, wins=False,
            results=False, venues=True, institutions=False, check_ins=False, iron=False):
        """Returns the debate set, with aff_team and neg_team populated.
        This is basically a prefetch-like operation, except that it also figures
        out which team is on which side, and sets attributes accordingly."""
        from adjallocation.models import DebateAdjudicator
        from draw.models import DebateTeam
        from participants.models import Speaker
        from results.prefetch import populate_confirmed_ballots, populate_wins, populate_checkins

        debates = self.debate_set.filter(*filter_args, **filter_kwargs)
        if results:
            debates = debates.prefetch_related('ballotsubmission_set',
                'ballotsubmission_set__submitter', 'ballotsubmission_set__participant_submitter')
        if adjudicators:
            debates = debates.prefetch_related(
                Prefetch('debateadjudicator_set',
                    queryset=DebateAdjudicator.objects.select_related('adjudicator__institution')),
            )
        if venues:
            debates = debates.select_related('venue').prefetch_related('venue__venuecategory_set')
        if check_ins:
            debates = debates.select_related('checkin_identifier')

        if teams or wins or institutions or speakers or iron:
            debateteam_prefetch_queryset = DebateTeam.objects.select_related('team')
            if institutions:
                debateteam_prefetch_queryset = debateteam_prefetch_queryset.select_related('team__institution')
            if speakers:
                debateteam_prefetch_queryset = debateteam_prefetch_queryset.prefetch_related(
                    Prefetch('team__speaker_set', queryset=Speaker.objects.order_by('name')))
            if iron:
                debateteam_prefetch_queryset = debateteam_prefetch_queryset.annotate(
                    iron=Count('teamscore', filter=Q(
                        teamscore__has_ghost=True,
                        teamscore__ballot_submission__confirmed=True,
                    ), distinct=True),
                    iron_prev=Count('team__debateteam__teamscore', filter=Q(
                        team__debateteam__teamscore__has_ghost=True,
                        team__debateteam__teamscore__ballot_submission__confirmed=True,
                        team__debateteam__debate__round=self.prev,
                    ), distinct=True),
                )

            debates = debates.prefetch_related(
                Prefetch('debateteam_set', queryset=debateteam_prefetch_queryset))

        if ordering:
            debates = debates.order_by(*ordering)

        # These functions populate relevant attributes of each debate, operating in-place
        if results:
            populate_confirmed_ballots(debates, motions=True, results=True)
        if wins:
            populate_wins(debates)
        if check_ins:
            populate_checkins(debates, self.tournament)

        return debates

    # --------------------------------------------------------------------------
    # Convenience querysets
    # --------------------------------------------------------------------------

    @property
    def active_teams(self):
        return self.tournament.team_set.filter(round_availabilities__round=self)

    @property
    def active_adjudicators(self):
        return self.tournament.relevant_adjudicators.filter(round_availabilities__round=self)

    @property
    def active_venues(self):
        return self.tournament.relevant_venues.filter(round_availabilities__round=self)

    def unused_venues(self):
        return self.active_venues.exclude(debate__round=self)

    def unused_adjudicators(self):
        return self.active_adjudicators.exclude(debateadjudicator__debate__round=self)

    def unused_teams(self):
        return self.active_teams.exclude(debateteam__debate__round=self)

    # --------------------------------------------------------------------------
    # Other convenience properties
    # --------------------------------------------------------------------------

    def _rounds_in_same_sequence(self):
        rounds = self.tournament.round_set.all()
        if self.is_break_round:
            rounds = rounds.filter(Q(stage=Round.Stage.PRELIMINARY) | Q(break_category=self.break_category))
        return rounds

    @cached_property
    def prev(self):
        """Returns the round that comes before this round. If this is a break
        round, then it returns the latest preceding round that is either in the
        same break category or is a preliminary round."""
        return self._rounds_in_same_sequence().filter(seq__lt=self.seq).order_by('seq').last()

    @cached_property
    def next(self):
        """Returns the round that comes after this round. If this is a break
        round, then it returns the next round that is either in the same break
        category or is a preliminary round."""
        return self._rounds_in_same_sequence().filter(seq__gt=self.seq).order_by('seq').first()

    @cached_property
    def is_last(self):
        """Returns a boolean if no next round in the sequence exists."""
        return not self._rounds_in_same_sequence().filter(seq__gt=self.seq).exists()

    @cached_property
    def is_break_round(self):
        return self.stage == self.Stage.ELIMINATION

    @property
    def is_current(self):
        """Returns True if this round is a current round."""
        # For performance, self._is_current may be set by Tournament.rounds_for_nav,
        # which should be kept consistent with this implementation.
        # This should also be kept consistent with Tournament.current_rounds.
        if not hasattr(self, '_is_current'):
            if self.completed:
                self._is_current = False
            elif self.is_break_round and not self.debate_set.exists():
                self._is_current = False
            elif not self.is_break_round:
                anchor = (self.tournament.round_set.filter(
                    stage=Round.Stage.PRELIMINARY, completed=False,
                ).order_by('seq').first())
                if anchor is None:
                    self._is_current = False
                else:
                    self._is_current = self.schedule_group == anchor.schedule_group
            else:
                self._is_current = True
        return self._is_current

    @property
    def motions_good_for_public(self):
        return self.motions_status == self.MotionsStatus.MOTIONS_RELEASED or not self.motion_set.exists()

    @property
    def draw_released_for_public(self):
        return self.draw_status in [self.Status.RELEASED, self.Status.TEAMS_RELEASED]

    @property
    def motions_released(self):
        return self.motions_status == self.MotionsStatus.MOTIONS_RELEASED

    @property
    def ballots_per_debate(self):
        return self.tournament.ballots_per_debate(self.stage)


class ScheduleEvent(models.Model):

    class Types(models.TextChoices):
        CHECK_IN = 'C', _("Check-in")
        BRIEFING = 'I', _("Briefing")
        DRAW = 'T', _("Draw/motion announcement")
        PREP = 'P', _("Preparation time")
        DEBATE = 'D', _("Debate")
        ADJUDICATION = 'J', _("Adjudication")
        REST = 'R', _("Meal/break")
        BREAK = 'B', _("Break announcement")
        AWARDS = 'A', _("Award ceremony")
        OTHER = 'O', _("Other")

    tournament = models.ForeignKey(Tournament, models.CASCADE, verbose_name=_("tournament"),
                                   help_text=_("The tournament the event takes place in"))
    title = models.CharField(max_length=100, blank=True, verbose_name=_("title"),
                             help_text=_("Optional custom title; leave blank to use the event type and round"))
    type = models.CharField(max_length=1, choices=Types.choices, default=Types.OTHER, verbose_name=_("event type"),
                            help_text=_("What sort of event this is, use \"Other\" if the type is not available"))

    start_time = models.DateTimeField(verbose_name=_("start time"),
                                      help_text=_("The time the event starts"))
    end_time = models.DateTimeField(blank=True, null=True, verbose_name=_("end time"),
                                    help_text=_("The time at which the event ends, may be empty"))

    round = models.ForeignKey(Round, models.PROTECT, blank=True, null=True, verbose_name=_("round"),
                              help_text=_("If the event belongs to a specific round, which round"))

    class Meta:
        verbose_name = _('schedule event')
        verbose_name_plural = _('schedule events')
        ordering = ['tournament', 'start_time']

    @property
    def display_title(self):
        if self.title:
            return self.title

        title_parts = []
        if self.round_id:
            title_parts.append(self.round.name)
        title_parts.append(str(self.get_type_display()))
        return " — ".join(title_parts)

    def __str__(self):
        return "[%s] %s (%s)" % (self.tournament, self.display_title, self.start_time)
