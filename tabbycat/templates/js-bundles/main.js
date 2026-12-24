// The base template with universal or near-universal functionality (imported on all pages)
import { createApp, defineAsyncComponent } from 'vue'
import { createPinia } from 'pinia'
import * as Sentry from '@sentry/vue';
import { createIcons } from 'lucide'
import { icons } from '../icons.js'
import * as bootstrap from 'bootstrap'
const $ = window.jQuery
window.bootstrap = bootstrap

// Generic Templates
import CheckboxTablesContainer from '../tables/CheckboxTablesContainer.vue'
import AvailabilityMatrixContainer from '../../availability/templates/AvailabilityMatrixContainer.vue'
import TablesContainer from '../tables/TablesContainer.vue'
// App Templates
import AvailabilityTableContainer from '../../availability/templates/AvailabilityTableContainer.vue'
import EliminationBracketContainer from '../../breakqual/templates/EliminationBracketContainer.vue'
import CheckInStatusContainer from '../../checkins/templates/CheckInStatusContainer.vue'
import DiversityContainer from '../../participants/templates/DiversityContainer.vue'
import PrintableBallot from '../../printing/templates/PrintableBallot.vue'
import BallotEntryContainer from '../../results/templates/BallotEntryContainer.vue'
import ResultsTablesContainer from '../../results/templates/ResultsTablesContainer.vue'
import QuestionEditorContainer from '../../registration/templates/QuestionEditorContainer.vue'
import ScheduleEditorContainer from '../../tournaments/templates/ScheduleEditorContainer.vue'
import ActionHistoryBanner from '../../tournaments/templates/ActionHistoryBanner.vue'
import ActionLogItem from '../../tournaments/templates/ActionLogItem.vue'
import TournamentOverviewContainer from '../../tournaments/templates/TournamentOverviewContainer.vue'
// Allocations
import EditDebateAdjudicatorsContainer from '../../adjallocation/templates/EditDebateAdjudicatorsContainer.vue'
import EditPanelAdjudicatorsContainer from '../../adjallocation/templates/EditPanelAdjudicatorsContainer.vue'
import EditDebateTeamsContainer from '../../draw/templates/EditDebateTeamsContainer.vue'
import EditDebateVenuesContainer from '../../venues/templates/EditDebateVenuesContainer.vue'
import { useDragAndDropStore } from '../../templates/allocations/DragAndDropStore'

// Setup the main constructs used for custom components
const vueComponents = {}

// Setup error logging (should happen before other imports)
if (window.buildData.sentry === true) {
  try {
    Sentry.init({
      dsn: 'https://88a028d7eb504d93a1e4c92e077d6ce5@o85113.ingest.sentry.io/185378',
      release: window.buildData.version,
      integrations: (integrations) =>
        integrations.filter((integration) => integration.name !== "Vue"),
    })
  } catch (e) {
    console.error('Failed to initialize Sentry:', e)
  }
}

// -----------------------------------------------------------------------------
// TCI: jQuery, Lodash, and Boostrap
// -----------------------------------------------------------------------------

// Add alerts programmatically
$.fn.extend({
  showAlert: function (alerttype, message, timeout) {
    $('#messages-container').prepend(`
      <div id='alertdiv' class='alert alert-${alerttype} fade show'>
        <button type='button' class='btn-close' data-bs-dismiss='alert' aria-label='Close'>
        </button>${message}
      </div>`)
    if (timeout && timeout !== 0) {
      setTimeout(() => {
        const alertEl = document.getElementById('alertdiv')
        if (alertEl) bootstrap.Alert.getOrCreateInstance(alertEl).close()
      }, timeout)
    }
  },
  loadButton: function () {
    // Can't use disable attr as some submission button need to pass their value
    $('button').prop('disabled', true)
  },
  resetButton: function () {
    $('button').prop('disabled', false)
  },
})

// -----------------------------------------------------------------------------
// TCI: Mount global jquery stuff here
// -----------------------------------------------------------------------------

$(document).ready(() => {
  // Enable hover tooltips for all elements
  new bootstrap.Tooltip(document.body, { selector: '[data-bs-toggle=tooltip]', html: true })

  // Render icons in server-generated templates as SVG.
  createIcons({ icons, nameAttr: 'data-icon', attrs: { class: 'svg-icon' } })

  // Remove the pre-expanded sidebar states for mobile (they overlap)
  if ($(window).width() < 768) {
    $('#sidebar .collapse').removeClass('show')
  }

  // Keep the submit button enabled so its action is included in the request.
  let submittingForms = new WeakSet()
  document.addEventListener('submit', (event) => {
    if (event.defaultPrevented) return

    const form = event.target
    if (submittingForms.has(form)) {
      event.preventDefault()
      return
    }

    submittingForms.add(form)
    // A later submit handler can cancel navigation and leave the form open.
    window.setTimeout(() => {
      if (event.defaultPrevented) submittingForms.delete(form)
    }, 0)
  })
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) submittingForms = new WeakSet()
  })

  // Auto disable submit buttons for buttons that POST
  $('.submit-disable').click((event) => {
    $.fn.loadButton(event.target)
  })

  // Focus '/' on table search
  if ($('#table-search').length) {
    $(document).keypress((e) => {
      if ((e.which === 47 || e.key === '/') && !$('#table-search').is(':focus')) {
        $('#table-search').focus()
        e.preventDefault() // Stop the keystroke
      }
    })
  }

  // IE 11 has no endsWith(); do a quick polyfill if that is the case
  // https://developer.mozilla.org/en/docs/Web/JavaScript/Reference/Global_Objects/String/endsWith
  if (!String.prototype.endsWith) {

    String.prototype.endsWith = function (search, thisLength) {
      if (thisLength === undefined || thisLength > this.length) {

        thisLength = this.length
      }
      return this.substring(thisLength - search.length, thisLength) === search
    }
  }

  // Set Highlights on Navigation Elements
  const currentUrl = window.location.href
  if ($('.admin-sidebar').length) {
    // For admin area
    $('.admin-sidebar a.list-group-item').filter((index, elem) =>
      currentUrl.endsWith($(elem).attr('href'))).addClass('active')
    // Expand sidebar if an item within a section is active (if not on mobile)
    const isMobile = window.matchMedia('only screen and (max-width: 576px)')
    if (!isMobile.matches) {
      const menuSectionClass = '.list-group-item.d-inline-block:not(.main-menu-item)'
      const listGroups = $(menuSectionClass).filter((index, elem) =>
        $(elem).find('a.list-group-item.active').length > 0)
      listGroups.children('a').attr('aria-expanded', 'true')
      listGroups.children('div').addClass('show')
    }
  } else {
    // For assistant and public navs
    $('#collapsed-main-nav a').each(function (index, elem) {
      if (currentUrl.endsWith($(elem).attr('href'))) {
        $(this).addClass('active')
        const parentMenuItem = $(this).parent().parent()
        if (parentMenuItem.hasClass('dropdown')) {
          $(parentMenuItem, '> .nav-link').addClass('active')
        }
      }
    })
  }
})

// -----------------------------------------------------------------------------
// Vue General Components Setup
// -----------------------------------------------------------------------------

// Table-based Views
vueComponents.TablesContainer = TablesContainer
vueComponents.CheckboxTablesContainer = CheckboxTablesContainer
vueComponents.AvailabilityMatrixContainer = AvailabilityMatrixContainer
vueComponents.ResultsTablesContainer = ResultsTablesContainer
vueComponents.AvailabilityTableContainer = AvailabilityTableContainer
// Checkin Statuses
vueComponents.CheckInStatusContainer = CheckInStatusContainer
// Break Bracket
vueComponents.EliminationBracketContainer = EliminationBracketContainer
// Divisions Containers
vueComponents.DiversityContainer = DiversityContainer
vueComponents.ScheduleEditorContainer = ScheduleEditorContainer
vueComponents.QuestionEditorContainer = QuestionEditorContainer
vueComponents.ActionHistoryBanner = ActionHistoryBanner
vueComponents.ActionLogItem = ActionLogItem
vueComponents.TournamentOverviewContainer = TournamentOverviewContainer
// Printables
vueComponents.PrintableBallot = PrintableBallot
// Allocations New
vueComponents.EditDebateAdjudicatorsContainer = EditDebateAdjudicatorsContainer
vueComponents.EditPanelAdjudicatorsContainer = EditPanelAdjudicatorsContainer
vueComponents.EditDebateTeamsContainer = EditDebateTeamsContainer
vueComponents.EditDebateVenuesContainer = EditDebateVenuesContainer
// Ballots New
vueComponents.BallotEntryContainer = BallotEntryContainer

// -----------------------------------------------------------------------------
// Asynchronously Loaded Components Setup (defer loading to reduce bundle)
// -----------------------------------------------------------------------------

// Note the 3d graphs are async loaded inline as part of components: {}
// Check-Ins (thus delays loading quagga)
vueComponents.CheckInScanContainer = defineAsyncComponent(() => import('../../checkins/templates/CheckInScanContainer.vue'))

// -----------------------------------------------------------------------------
// Main Vue Instance
// -----------------------------------------------------------------------------

// This is the main data package setout in the django template
const vueData = window.vueData // We need to mount props from the window itself

// Vue Transations Setup
// Mixin that maps methods in Vue to what django's equivalents; passing args
const vueTranslationMixin = {
  methods: {
    tct: function (text, variables) {
      // Convenience function to wrap interpolate and translate at once
      const fmt = window.gettext(text) // E.g. "Did %s deliver the adj?"
      // Variables must be an array
      return window.interpolate(fmt, variables)
    },
    gettext: function () {
      return window.gettext.apply(this, arguments)
    },
    ngettext: function () {
      return window.ngettext.apply(this, arguments)
    },
    interpolate: function () {
      return window.interpolate.apply(this, arguments)
    },
    get_format: function () {
      return window.get_format.apply(this, arguments)
    },
    gettext_noop: function () {
      return window.gettext_noop.apply(this, arguments)
    },
    pgettext: function () {
      return window.pgettext.apply(this, arguments)
    },
    npgettext: function () {
      return window.npgettext.apply(this, arguments)
    },
    pluralidx: function () {
      return window.pluralidx.apply(this, arguments)
    },
  },
}

const pinia = createPinia()

// Only instantiate Vue if there is set vueData; otherwise the mount is missing
if (typeof vueData !== 'undefined') {
  // Many templates share the vueTable base but don't provide data
  if ('tablesData' in vueData && vueData.tablesData === null) {
    // Is an empty table; do not mount
  } else {
    const app = createApp({
      components: vueComponents,
      data: () => vueData,
    })
    if (window.buildData.sentry === true) {
      Sentry.addIntegration(Sentry.vueIntegration({ app }));
    }
    app.use(pinia)
    useDragAndDropStore(pinia)
    app.mixin(vueTranslationMixin)
    app.mount('#vueMount')
  }
}
