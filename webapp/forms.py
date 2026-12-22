import datetime

from django.contrib.auth import password_validation
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm, PasswordResetForm, SetPasswordForm
from django.contrib.auth.models import User
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import Q
from django.utils.html import strip_tags
from django.forms import ModelForm, CharField, TextInput, PasswordInput, Textarea, \
    Select, Form, EmailInput, NumberInput, DateInput, TimeInput, FileInput, HiddenInput, CheckboxInput, \
    ModelMultipleChoiceField, EmailField, ModelChoiceField, BooleanField, URLInput, ChoiceField, \
    inlineformset_factory, DateField, TimeField, Widget, Field, MultipleHiddenInput, CheckboxSelectMultiple, \
    ClearableFileInput, FileField, DecimalField, RadioSelect
from django_recaptcha.fields import ReCaptchaField
from django_recaptcha.widgets import ReCaptchaV2Checkbox, ReCaptchaV2Invisible

from webapp.models import Table, TableLink, UserProfile, Comment, Player, Location, GuestProfile, Member, Membership, MembershipDocument, Game, LocationGame, PlayArea, Festival, FestivalDate, Sponsor, Event, EventDate, PhysicalTable, EventTableCategory, EventGame, EventGameTag, LocationGameTag, LocationNetwork, Network, Banner
from webapp.services.duplication import MAX_DUPLICATES
from webapp.services.game_library_csv import read_game_library_csv
from webapp.services.members_csv import MAX_CSV_SIZE_BYTES, read_members_csv
from webapp.services.game_loans import active_members, default_loan_due_date, member_profiles
from webapp.services.images import COVER_MAX_SIDE, COVER_UPLOAD_MAX_BYTES, COVER_UPLOAD_MAX_JPEG_PIXELS, COVER_UPLOAD_MAX_PIXELS, \
    validate_network_logo

from django.urls import reverse
from django.utils.http import urlencode
from django.template.defaultfilters import filesizeformat
from django.utils import timezone
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _


class CustomTextInputWidget(TextInput):
    def __init__(self, attrs=None, placeholder=""):
        super().__init__(attrs={
            'class': 'form-control', 'placeholder': placeholder, 'autocomplete': 'new-password', **(attrs or {})})


class CustomPasswordInputWidget(PasswordInput):
    def __init__(self, attrs=None, placeholder=""):
        super().__init__(attrs={
            'class': 'form-control', 'placeholder': placeholder, 'autocomplete': 'new-password', **(attrs or {})})


class CustomSelectWidget(Select):
    def __init__(self, attrs=None, choices=()):
        super().__init__(attrs)
        self.attrs.setdefault('class', 'form-select')
        self.choices = choices


class CustomTextareaWidget(Textarea):
    def __init__(self, attrs=None, placeholder="", style="min-height: 100px"):
        super().__init__(attrs={
            'class': 'form-control',
            'placeholder': placeholder,
            'style': style,
            **(attrs or {})
        })


class CustomEmailWidget(EmailInput):
    def __init__(self, attrs=None, placeholder=""):
        super().__init__(attrs={'class': 'form-control', 'placeholder': placeholder, **(attrs or {})})


class CustomDateInputWidget(DateInput):
    def __init__(self, attrs=None, placeholder=""):
        super().__init__(
            attrs={
                'type': 'date',
                'class': 'form-control date-input',
                'placeholder': placeholder, **(attrs or {})
            },
            format='%Y-%m-%d'
        )


class CustomCheckboxInputWidget(CheckboxInput):
    def __init__(self, attrs=None):
        super().__init__(attrs={
            'class': 'form-check-input',
            'role': 'switch',
            'autocomplete': 'new-password', **(attrs or {})})




_TW_INPUT = (
    'w-full rounded-xl border border-divider px-4 py-3 text-sm text-content '
    'placeholder:text-content-muted focus:outline-none focus:ring-2 '
    'focus:ring-focus/20 focus:border-focus bg-surface transition-colors'
)
_TW_INPUT_ERR = (
    'w-full rounded-xl border border-danger px-4 py-3 text-sm text-content '
    'placeholder:text-content-muted focus:outline-none focus:ring-2 '
    'focus:ring-danger/20 focus:border-danger bg-surface transition-colors'
)


def _enhance_phone_widget(field):
    """Turn a PhoneNumberField's single input into a tel input enhanced by
    intl-tel-input (see partials/intl_tel_input.html). The JS rewrites the
    value to E.164 on submit; server validation stays with the model field."""
    widget = field.widget
    widget.input_type = 'tel'
    widget.attrs['autocomplete'] = 'tel'
    widget.attrs['class'] = f"{widget.attrs.get('class', '')} js-intl-tel-input".strip()


class SearchPickerWidget(Widget):
    """Picks an object through a search modal instead of a select.

    Renders a hidden input holding the selected value, a "select" button and a card
    for the current choice; static/js/search_picker.js drives the shared modal
    and queries the JSON search at `search_url` (see webapp/api/search_views.py).
    Subclasses set the search URL, the texts and how to show the current value.
    """
    template_name = 'partials/_search_picker_widget.html'
    search_url_name = None
    value_key = 'id'
    min_length = 2
    image_class = 'rounded-lg'
    button_label = _('Select')
    placeholder = _('Search…')
    hint = ''
    no_results_text = _('No results found.')
    badge_text = ''
    #: Title of the quick picks listed while the search is empty (see get_defaults_url).
    defaults_title = ''
    #: Title over the results that can't be picked (`disabled`, with a `note` saying why), listed last.
    unavailable_title = ''
    #: Title of the search dialog; the button label when empty.
    dialog_title = ''
    #: Picking is the action: the form is sent as soon as an item is picked or cleared.
    submit_on_select = False
    #: Id of a json_script list filtered in the browser instead of the search URL.
    local_items_id = ''
    #: Show the favorite star next to results flagged `is_favorite`.
    show_favorite = False

    class Media:
        js = ('js/search_picker.js',)

    def __init__(self, attrs=None, button_label=None):
        super().__init__(attrs)
        if button_label:
            self.button_label = button_label
        #: Ids never offered by the search (e.g. the players already at the table).
        self.exclude_ids = []
        #: An optional narrowing of the search: a checkbox in the modal, on by default, labelled
        #: `filter_label`, that adds the `filter_param` query ("key=value") to the search URLs.
        self.filter_param = ''
        self.filter_label = ''

    def get_search_url(self):
        return reverse(self.search_url_name)

    def get_defaults_url(self):
        """JSON list shown while the search is empty, or None for no quick picks."""
        return None

    def get_item(self, value):
        """The search result dict (title, subtitle, image_url) for the current value."""
        raise NotImplementedError

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        item = self.get_item(value) if value and (self.value_key != 'id' or str(value).isdigit()) else None
        context['widget'].update({
            'item': item,
            'value_key': self.value_key,
            'selected_value': item[self.value_key] if item else '',
            'search_url': self.get_search_url(),
            'min_length': self.min_length,
            'image_class': self.image_class,
            'button_label': self.button_label,
            'dialog_title': self.dialog_title or self.button_label,
            'submit_on_select': self.submit_on_select,
            'local_items_id': self.local_items_id,
            'placeholder': self.placeholder,
            'hint': self.hint,
            'no_results_text': self.no_results_text,
            'badge_text': self.badge_text,
            'defaults_url': self.get_defaults_url(),
            'defaults_title': self.defaults_title,
            'unavailable_title': self.unavailable_title,
            'show_favorite': self.show_favorite,
            'exclude': ','.join(str(pk) for pk in self.exclude_ids),
            'filter_param': self.filter_param,
            'filter_label': self.filter_label,
        })
        return context


class UserPickerWidget(SearchPickerWidget):
    """Picks a UserProfile by nickname, public full name or exact email."""
    search_url_name = 'user-search'
    image_class = 'rounded-full'
    button_label = _('Select a user')
    placeholder = _('Nickname, name or email…')
    hint = _('Search by nickname, by name (if the user chose to show it) or by full email address.')
    no_results_text = _('No users found.')
    badge_text = _('Email match')
    defaults_title = _('Your favorites')
    show_favorite = True

    @property
    def min_length(self):
        return USER_SEARCH_MIN_LENGTH

    def get_defaults_url(self):
        return reverse(self.search_url_name) + '?favorites=1'

    def get_item(self, value):
        from webapp.api.search_views import user_profile_result
        profile = UserProfile.objects.select_related('user').filter(pk=value).first()
        return profile and user_profile_result(profile)


class LocationPickerWidget(SearchPickerWidget):
    """Picks a Location by name or city."""
    search_url_name = 'location-search'
    button_label = _('Select a location')
    placeholder = _('Search by name or city…')
    no_results_text = _('No locations found.')

    def __init__(self, attrs=None, button_label=None, *, value_key='id', scope=None, suggested=False,
                 chip_label=None):
        super().__init__(attrs, button_label)
        if chip_label:
            # A filter chip of a list page: the filter's name, the search titled by button_label
            self.template_name = 'partials/_search_picker_chip.html'
            self.dialog_title, self.button_label = self.button_label, chip_label
            self.submit_on_select = True
        self.value_key = value_key
        self.scope = scope
        #: List the user's locations (or the busiest ones) while the search is empty.
        self.suggested = suggested
        if suggested:
            self.defaults_title = _('Suggested locations')

    def get_search_url(self):
        return reverse(self.search_url_name, query={'scope': self.scope} if self.scope else None)

    def get_defaults_url(self):
        return reverse(self.search_url_name, query={'suggested': '1'}) if self.suggested else None

    def get_item(self, value):
        from webapp.api.search_views import location_result
        value = str(value).strip()
        if '\x00' in value:  # rejected by the field, but PostgreSQL can't even compare it
            return None
        location = Location.objects.filter(**{self.value_key: value}).first()
        return location and location_result(location)


class CreatableLocationPickerWidget(LocationPickerWidget):
    """Picks a location where the user may create tables (plan F2): the search and the quick
    picks come from api/locations/creatable/, and picking it opens the table form."""
    search_url_name = 'location-creatable'
    submit_on_select = True

    def __init__(self, attrs=None, button_label=None):
        super().__init__(attrs, button_label or _('Search another location'), value_key='slug', suggested=True)
        self.dialog_title = _('Where do you play?')
        self.defaults_title = _('Your locations')

    def get_search_url(self):
        return reverse(self.search_url_name)

    def get_defaults_url(self):
        return reverse(self.search_url_name, query={'suggested': '1'})


class MemberPickerWidget(SearchPickerWidget):
    """Picks a Member of `location` by name or linked nickname (managers only)."""
    min_length = 1
    image_class = 'rounded-full'
    button_label = _('Select a member')
    placeholder = _('Name or nickname…')
    no_results_text = _('No members found.')
    show_favorite = True

    def __init__(self, location, attrs=None, button_label=None, *, active_only=False):
        super().__init__(attrs, button_label)
        self.location = location
        self.active_only = active_only

    def get_search_url(self):
        url = reverse('member-search', kwargs={'slug': self.location.slug})
        return url + '?active=1' if self.active_only else url

    def get_item(self, value):
        from webapp.api.search_views import member_result
        members = active_members(self.location) if self.active_only else self.location.members.all()
        member = members.select_related('user_profile').filter(pk=value).first()
        return member and member_result(member)


class LinkableEventPickerWidget(SearchPickerWidget):
    """Picks an event to link or invite to a festival (managers only)."""
    button_label = _('Select an event')
    placeholder = _('Search by event or location…')
    no_results_text = _('No events found.')
    defaults_title = _('Suggested events')
    unavailable_title = _('Dates not compatible')

    def __init__(self, festival, attrs=None, button_label=None):
        super().__init__(attrs, button_label)
        self.festival = festival

    def get_search_url(self):
        return reverse('festival-linkable-search', kwargs={'slug': self.festival.slug})

    def get_defaults_url(self):
        return reverse('festival-linkable-search', kwargs={'slug': self.festival.slug}, query={'suggested': '1'})

    def get_item(self, value):
        from webapp.api.search_views import linkable_event_result
        event = (Event.objects.select_related('organizer_location').prefetch_related('dates')
                 .filter(pk=value).first())
        return event and linkable_event_result(event)


class FestivalPickerWidget(SearchPickerWidget):
    """Picks a festival an event may ask to join (its managers only): the twin of LinkableEventPickerWidget."""
    button_label = _('Select a festival')
    placeholder = _('Search by name or city…')
    no_results_text = _('No festivals found.')
    defaults_title = _('Upcoming festivals')
    unavailable_title = _('Dates not compatible')

    def __init__(self, event, attrs=None, button_label=None):
        super().__init__(attrs, button_label)
        self.event = event

    def get_search_url(self):
        return reverse('event-linkable-festival-search', kwargs={'slug': self.event.slug})

    def get_defaults_url(self):
        return reverse('event-linkable-festival-search', kwargs={'slug': self.event.slug}, query={'suggested': '1'})

    def get_item(self, value):
        from webapp.api.search_views import festival_result
        festival = (Festival.objects.select_related('venue_location').prefetch_related('dates')
                  .filter(pk=value).first())
        return festival and festival_result(festival)


class TailwindForm(Form):
    def __init__(self, *args, **kwargs):
        # Never touch self.errors here: on a bound form it would validate the
        # form before subclasses finish tweaking their fields (required,
        # querysets, ...), and those tweaks would be ignored. The error style
        # is applied in full_clean() instead.
        super(Form, self).__init__(*args, **kwargs)
        css = _TW_INPUT
        for field in self.fields.values():
            w = field.widget
            if isinstance(w, HiddenInput):
                continue
            if isinstance(w, SearchPickerWidget):  # styled by its own template
                continue
            if isinstance(w, TimeInput):
                field.widget = TimeInput(format='%H:%M', attrs={'type': 'time', 'class': css})
            elif isinstance(w, DateInput):
                field.widget = DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'class': css})
            elif isinstance(w, Textarea):
                field.widget = Textarea(attrs={'class': f'{css} resize-none', 'rows': 4})
            elif isinstance(w, CheckboxInput):
                field.widget.attrs['class'] = 'w-4 h-4 rounded border-divider text-link focus:ring-focus'
            elif isinstance(w, (TextInput, EmailInput, URLInput, NumberInput)):
                field.widget.attrs['class'] = css
            elif isinstance(w, Select):
                field.widget.attrs['class'] = css

    def full_clean(self):
        super().full_clean()
        # Switch the fields with errors to the red style, leaving alone the
        # widgets a subclass has restyled on its own.
        for field_name in self.errors:
            field = self.fields.get(field_name)
            css = field.widget.attrs.get('class', '') if field else ''
            if css.startswith(_TW_INPUT):
                field.widget.attrs['class'] = _TW_INPUT_ERR + css[len(_TW_INPUT):]


def validate_custom_cover_size(cover):
    """Reject freshly uploaded cover images over the allowed file size or pixel count.
    An unchanged existing image is a FieldFile without a fresh upload and is
    left untouched."""
    if isinstance(cover, UploadedFile) and cover.size > COVER_UPLOAD_MAX_BYTES:
        raise ValidationError(_("The image is too large (max %(size)s).") % {
            'size': filesizeformat(COVER_UPLOAD_MAX_BYTES),
        })
    # ImageField.to_python sets `image` on new uploads, never on saved files.
    image = getattr(cover, 'image', None) if isinstance(cover, UploadedFile) else None
    if image is not None:
        is_jpeg = image.format in ('JPEG', 'MPO')
        max_pixels = COVER_UPLOAD_MAX_JPEG_PIXELS if is_jpeg else COVER_UPLOAD_MAX_PIXELS
        if image.width * image.height > max_pixels:
            raise ValidationError(_("The image has too many pixels (max %(max)s megapixels).") % {
                'max': max_pixels // 1_000_000,
            })
    return cover


class ImageInput(ClearableFileInput):
    """The file input of an image, alone: partials/_cover_field.html draws the rest, the same for
    every image (preview, «Remove current image» named as ClearableFileInput expects, crop editor)."""
    template_name = 'django/forms/widgets/input.html'

    def format_value(self, value):
        return None  # a file input shows no value


def image_input(form, name, *, crop=False, accept='image/*'):
    """Give `form`'s image field `name` the shared input: optional, removable, described by the
    component's help; `crop` lets the component crop it in the browser (COVER_MAX_SIDE)."""
    field = form.fields[name]
    field.required = False
    attrs = {'class': 'sr-only peer', 'accept': accept, 'aria-describedby': f'{form[name].auto_id}-help'}
    if crop:
        attrs['data-crop-max-side'] = COVER_MAX_SIDE
    field.widget = ImageInput(attrs=attrs)
    field.widget.is_required = False


class CroppedCoverMixin:
    """The `cover` of locations, events and festivals: optional, removable, size-checked, cropped
    in the browser by partials/_cover_field.html."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        image_input(self, 'cover', crop=True)
        self.fields['cover'].help_text = _("Max %(size)s") % {'size': filesizeformat(COVER_UPLOAD_MAX_BYTES)}

    def clean_cover(self):
        return validate_custom_cover_size(self.cleaned_data.get('cover'))


def clean_table_seats(form, cleaned_data):
    """Validate min/max players, shared by TableForm and EventTableForm.
    The columns are NOT NULL but the fields are optional (blank=True), so a
    blank value must never reach Table.save() as None (IntegrityError)."""
    if cleaned_data.get('unlimited_seats'):
        # min/max are irrelevant for unlimited tables: fall back to the model defaults.
        for name in ('min_players', 'max_players'):
            if cleaned_data.get(name) is None:
                cleaned_data[name] = Table._meta.get_field(name).default
        return
    for name in ('min_players', 'max_players'):
        if name not in form.errors and cleaned_data.get(name) is None:
            form.add_error(name, _("This field is required."))
        elif name not in form.errors and cleaned_data.get(name) < 1:
            form.add_error(name, _("Enter at least 1 player."))
    min_players = cleaned_data.get('min_players')
    max_players = cleaned_data.get('max_players')
    if min_players is not None and max_players is not None and min_players >= 1 and max_players >= 1 and max_players < min_players:
        form.add_error('max_players', _("Maximum players cannot be less than minimum players."))


def setup_table_station_fields(form, play_areas, stations):
    """Limit the play area and station dropdowns to the given querysets, shared
    by TableForm and EventTableForm. Areas show their bare name (their __str__
    repeats the event or location), stations are prefixed by their area."""
    stations = stations.select_related('play_area')
    form.fields['play_area'].queryset = play_areas
    form.fields['play_area'].label_from_instance = lambda a: a.name
    form.fields['physical_table'].queryset = stations
    form.fields['physical_table'].widget.station_area_map = {s.pk: s.play_area_id for s in stations}
    form.fields['physical_table'].label_from_instance = (
        lambda s: f"{s.play_area.name} — {s.name}" if s.play_area_id else s.name
    )


def clean_table_station(form, cleaned_data):
    """The selected station must belong to the selected play area, shared by
    TableForm and EventTableForm. With no area picked, the station's own area is
    taken (the form's JS does the same when a station is picked)."""
    physical_table = cleaned_data.get('physical_table')
    if not physical_table:
        return
    play_area = cleaned_data.get('play_area')
    if play_area is None and 'play_area' not in form.errors:
        play_area = cleaned_data['play_area'] = physical_table.play_area
    if physical_table.play_area_id != (play_area.id if play_area else None):
        form.add_error('physical_table', _("The selected station does not belong to the selected area."))


class AreaTaggedSelect(Select):
    """Select that tags each <option> with a data-area attribute, so the station
    dropdown can be filtered client-side by the selected play area."""
    station_area_map = {}

    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        pk = getattr(value, 'value', value)
        area_id = self.station_area_map.get(pk)
        if area_id is not None:
            option['attrs']['data-area'] = str(area_id)
        return option


def _setup_table_text_fields(form):
    """Shared wording and sizing for a table's optional title and notes."""
    if 'title' in form.fields:
        form.fields['title'].widget.attrs['placeholder'] = _(
            "Optional: without one, the game's name is used")
    if 'description' in form.fields:
        form.fields['description'].label = _('Table notes')
        form.fields['description'].widget.attrs.update({
            'rows': 3,
            'placeholder': _('e.g. Rules explained from scratch, expansion included, beginner-friendly…'),
        })


class TableForm(ModelForm, TailwindForm):
    class Meta:
        model = Table
        # Explicit allowlist: results, season, external players, event and status are never set here
        fields = [
            'title', 'description', 'location', 'play_area', 'physical_table',
            'min_players', 'max_players', 'unlimited_seats', 'date', 'time', 'duration',
            'game', 'custom_cover',
        ]
        widgets = {
            'location': HiddenInput(),
            'physical_table': AreaTaggedSelect(),
            'game': HiddenInput(),  # set by the game search modal (_bgg_game_modal.html)
        }

    def __init__(self, *args, location=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        _setup_table_text_fields(self)
        image_input(self, 'custom_cover')
        self.fields['custom_cover'].help_text = _("Max %(size)s") % {'size': filesizeformat(COVER_UPLOAD_MAX_BYTES)}
        self.staff_assigned_station = False
        if 'location' in self.fields:
            self.fields['location'].queryset = (
                Location.objects.filter(pk=location.pk) if location is not None else Location.objects.none()
            )
        if 'date' in self.fields:  # not on TableDuplicateForm
            self.fields['date'].input_formats = ['%Y-%m-%d']
        self.fields['unlimited_seats'].widget.attrs.update({
            'class': 'w-4 h-4 rounded border-divider text-link cursor-pointer'})
        # Only the location's own play areas and stations can be picked
        # (TableDuplicateForm has neither field: copies keep the source's).
        if 'play_area' not in self.fields:
            return
        if location is not None:
            stations = PhysicalTable.objects.filter(location=location)
            can_manage = bool(user and user.is_authenticated and (
                user.is_superuser or location.is_manager(user.user_profile)))
            if not can_manage:
                stations = stations.filter(is_visible=True)
            setup_table_station_fields(self, PlayArea.objects.filter(location=location), stations)
            # Keep a staff-assigned hidden station when its author edits the game.
            if (not can_manage and self.instance.physical_table_id
                    and not self.instance.physical_table.is_visible):
                self.staff_assigned_station = True
                self.fields.pop('physical_table')
                self.fields.pop('play_area')
                return
        else:
            self.fields['play_area'].queryset = PlayArea.objects.none()
            self.fields['physical_table'].queryset = PhysicalTable.objects.none()
        self.fields['play_area'].required = False
        self.fields['physical_table'].required = False

    def clean_custom_cover(self):
        return validate_custom_cover_size(self.cleaned_data.get('custom_cover'))

    def clean(self):
        cleaned_data = super().clean()
        clean_table_station(self, cleaned_data)
        clean_table_seats(self, cleaned_data)
        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        if commit:
            instance.save()
            self.save_m2m()
        return instance


class TableLinkForm(ModelForm):
    class Meta:
        model = TableLink
        fields = ['label', 'url']
        widgets = {
            'label': TextInput(attrs={
                'class': _TW_INPUT,
                'placeholder': _('e.g. Rulebook, Score sheet…'),
            }),
            'url': URLInput(attrs={
                'class': _TW_INPUT,
                'placeholder': 'https://…',
            }),
        }


# One row = one external link (label + url). Extra empty rows are added
# client-side by cloning empty_form, so extra=1 is enough as a starting point.
TableLinkFormSet = inlineformset_factory(
    Table, TableLink, form=TableLinkForm, extra=1, can_delete=True,
)


class DuplicateDatesForm(Form):
    """The dates of a duplicate page (partials/_duplicate_dates.html), one copy each: at least one,
    none in the past, at most MAX_DUPLICATES. `too_many_dates` says the limit for the copies'
    kind; the form of the copied item comes after this one in the bases."""
    dates = Field(required=False, widget=MultipleHiddenInput)
    too_many_dates = ''

    def clean_dates(self):
        try:
            dates = {datetime.date.fromisoformat(value) for value in self.cleaned_data['dates'] or []}
        except (TypeError, ValueError):
            raise ValidationError(_("Invalid date."))
        if not dates:
            raise ValidationError(_("Pick at least one date."))
        if len(dates) > MAX_DUPLICATES:
            raise ValidationError(self.too_many_dates % {'max': MAX_DUPLICATES})
        if min(dates) < timezone.localdate():
            raise ValidationError(_("Dates cannot be in the past."))
        return sorted(dates)


class TableDuplicateForm(DuplicateDatesForm, TableForm):
    """The table form of the duplicate page: one date becomes a list of dates
    (filled by the recurrence picker) and the copies may take the participants."""
    copy_players = BooleanField(required=False)
    too_many_dates = _("You can create at most %(max)d tables at once.")

    class Meta(TableForm.Meta):
        fields = ['title', 'description', 'game', 'custom_cover', 'min_players', 'max_players',
                  'unlimited_seats', 'time']


class DuplicateTableLinkForm(TableLinkForm):
    """Link row of the duplicate page. Rows start prefilled from the source
    table, so an untouched row must count as filled in (Django would skip it as
    unchanged), while a row the user emptied is skipped."""

    def has_changed(self):
        return any(self.data.get(self.add_prefix(name)) for name in ('label', 'url'))


class EventTableForm(ModelForm, TailwindForm):
    class Meta:
        model = Table
        # Explicit allowlist: results, season, external players, location and status are never set here
        fields = [
            'title', 'description', 'event', 'play_area', 'category', 'physical_table',
            'min_players', 'max_players', 'unlimited_seats', 'date', 'time', 'duration',
            'game', 'custom_cover',
        ]
        widgets = {
            'event': HiddenInput(),
            'physical_table': AreaTaggedSelect(),
            'game': HiddenInput(),  # set by the game search modal (_bgg_game_modal.html)
        }

    def __init__(self, *args, event=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        _setup_table_text_fields(self)
        self.event = event
        image_input(self, 'custom_cover')
        self.fields['custom_cover'].help_text = _("Max %(size)s") % {'size': filesizeformat(COVER_UPLOAD_MAX_BYTES)}
        if event is not None:
            self.fields['event'].queryset = Event.objects.filter(pk=event.pk)
            dates = event.dates.order_by('date')
            self.fields['date'].widget = Select(
                choices=[('', _('Select a date'))] + [
                    (str(ed.date), ed.date.strftime('%d/%m/%Y')) for ed in dates
                ],
                attrs={'class': _TW_INPUT}
            )
            self.fields['date'].input_formats = ['%Y-%m-%d']
            current_station = (self.instance.physical_table_id,) if self.instance.physical_table_id else ()
            setup_table_station_fields(self, event.effective_play_areas(),
                                       event.layout_stations_for(user, include=current_station))
            self.fields['category'].queryset = EventTableCategory.objects.filter(event=event)
        else:
            self.fields['event'].queryset = Event.objects.none()
            self.fields['date'].input_formats = ['%Y-%m-%d']
            self.fields['play_area'].queryset = PlayArea.objects.none()
            self.fields['physical_table'].queryset = PhysicalTable.objects.none()
            self.fields['category'].queryset = EventTableCategory.objects.none()
        self.fields['play_area'].required = False
        self.fields['physical_table'].required = False
        self.fields['category'].required = False
        self.fields['category'].empty_label = _('No category')
        self.fields['unlimited_seats'].widget.attrs.update({
            'class': 'w-4 h-4 rounded border-divider text-link cursor-pointer'})

    def clean_date(self):
        date = self.cleaned_data['date']
        if self.event:
            self.event.validate_table_date(date)
        return date

    def clean_custom_cover(self):
        return validate_custom_cover_size(self.cleaned_data.get('custom_cover'))

    def clean(self):
        cleaned_data = super().clean()
        clean_table_station(self, cleaned_data)
        clean_table_seats(self, cleaned_data)
        return cleaned_data


class CommentForm(ModelForm, TailwindForm):
    class Meta:
        model = Comment
        fields = ['content']
        labels = {
            'content': _('Your comment...'),
        }


class CustomLoginForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super(CustomLoginForm, self).__init__(*args, **kwargs)
        self.fields['username'].widget = CustomTextInputWidget()
        self.fields['username'].label = "Email"
        self.fields['password'].widget = CustomPasswordInputWidget()


class CustomPasswordResetForm(PasswordResetForm):
    def __init__(self, *args, **kwargs):
        super(CustomPasswordResetForm, self).__init__(*args, **kwargs)
        self.fields['email'].widget = CustomEmailWidget()


class CustomSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super(CustomSetPasswordForm, self).__init__(*args, **kwargs)
        self.fields['new_password1'].widget = CustomPasswordInputWidget()
        self.fields['new_password2'].widget = CustomPasswordInputWidget()


class UserRegistrationForm(ModelForm, TailwindForm):
    password = CharField(
        label=_("Password"),
        strip=False,
        widget=PasswordInput(attrs={'autocomplete': 'new-password'}),
    )
    nickname = CharField(max_length=255, label=_("Nickname"))
    address = CharField(max_length=255, required=False, label=_("City"))
    city = CharField(widget=HiddenInput(), required=False)
    latitude = CharField(widget=HiddenInput(), required=False)
    longitude = CharField(widget=HiddenInput(), required=False)
    # Hidden honeypot field: bots filling every input get rejected.
    website = CharField(required=False, widget=TextInput(attrs={
        'tabindex': '-1', 'autocomplete': 'off', 'aria-hidden': 'true',
    }))

    captcha = ReCaptchaField(widget=ReCaptchaV2Checkbox)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # User.email is blank=True, but here it is the login credential.
        self.fields['email'].required = True

        # Controlla se il form è stato inviato e se ci sono errori, per aggiungere la classe 'is-invalid'
        if self.is_bound:
            for field_name, field in self.fields.items():
                if field_name in self.errors:  # Controlla se il campo ha degli errori
                    css_classes = self.fields[field_name].widget.attrs.get('class', '')
                    if 'is-invalid' not in css_classes:
                        self.fields[field_name].widget.attrs['class'] = f'{css_classes} is-invalid'

    class Meta:
        model = User
        fields = ['email', 'password', 'nickname', 'address', 'city', 'latitude', 'longitude', 'website', 'captcha']

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip()
        if email and User.objects.filter(email__iexact=email).exists():
            raise ValidationError(_("Email already registered."))
        return email

    def clean_password(self):
        password = self.cleaned_data.get('password')
        if password:
            email = self.cleaned_data.get('email') or ''
            candidate = User(username=email, email=email)
            password_validation.validate_password(password, candidate)
        return password

    def clean_nickname(self):
        nickname = (self.cleaned_data.get('nickname') or '').strip()
        if not nickname:
            raise ValidationError(_("Insert nickname"))
        if UserProfile.objects.filter(nickname=nickname).exists():
            raise ValidationError(_("Profile with this Nickname already exists."))
        if len(nickname) > 25:
            raise ValidationError(
                _("Nickname can have at most 25 characters (it has %(count)d).") % {'count': len(nickname)}
            )
        return nickname

    def clean_website(self):
        if self.cleaned_data.get('website'):
            raise ValidationError(_("Unable to create the account. Please try again."))
        return ''

    def save(self, commit=True, next_url=''):
        if not commit:
            raise NotImplementedError("Can't create User and UserProfile without database save")

        user = super().save(commit=False)
        user.username = self.cleaned_data['email']
        user.set_password(self.cleaned_data['password'])

        address = (self.cleaned_data.get('address') or '').strip()
        city = (self.cleaned_data.get('city') or '').strip()
        latitude = (self.cleaned_data.get('latitude') or '').strip() or None
        longitude = (self.cleaned_data.get('longitude') or '').strip() or None

        with transaction.atomic():
            user.save()

            user_profile = UserProfile(
                user=user,
                nickname=self.cleaned_data['nickname'],
                address=address,
                city=city,
                latitude=latitude,
                longitude=longitude,
            )
            # For the verification email, sent by the post_save signal
            user_profile.signup_next_url = next_url
            user_profile.save()

        return user, user_profile



class UserProfileForm(ModelForm, TailwindForm):
    first_name = CharField(max_length=150, required=False, label=_("First name"))
    last_name = CharField(max_length=150, required=False, label=_("Last name"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['city'].widget = HiddenInput()
        self.fields['latitude'].widget = HiddenInput()
        self.fields['longitude'].widget = HiddenInput()
        if self.instance and self.instance.pk:
            self.fields['first_name'].initial = self.instance.user.first_name
            self.fields['last_name'].initial = self.instance.user.last_name
        # phone is the single-input PhoneNumberField auto-generated by ModelForm
        # (region IT), enhanced client-side with intl-tel-input.
        _enhance_phone_widget(self.fields['phone'])

    def save(self, commit=True):
        profile = super().save(commit=commit)
        if commit:
            user = profile.user
            user.first_name = self.cleaned_data['first_name']
            user.last_name = self.cleaned_data['last_name']
            user.save(update_fields=['first_name', 'last_name'])
        return profile

    class Meta:
        model = UserProfile
        fields = ['nickname', 'phone', 'address', 'city', 'latitude', 'longitude', 'show_full_name']


class UserProfileAvatarForm(ModelForm, TailwindForm):
    class Meta:
        model = UserProfile
        fields = ['avatar']


class LocationForm(CroppedCoverMixin, ModelForm, TailwindForm):
    city = CharField(widget=HiddenInput(), required=False)
    latitude = CharField(widget=HiddenInput(), required=False)
    longitude = CharField(widget=HiddenInput(), required=False)

    class Meta:
        model = Location
        # `creator` is deliberately absent: it is set on creation by the view
        # and changed only through the owner-only transfer flow. As an editable
        # (even hidden) field, anyone allowed to edit a location could take it
        # over or blank it by tampering with the posted value.
        fields = ['name', 'cover', 'description', 'address', 'city', 'latitude', 'longitude', 'website', 'opening_hours', 'default_table_time']
        # A plain text input: the browser's type="url" check would refuse
        # "www.example.com" before the URLField can add the missing https://.
        widgets = {
            'address': TextInput(attrs={'placeholder': _('Enter an address')}),
            'website': TextInput(attrs={
                'inputmode': 'url', 'autocapitalize': 'none', 'spellcheck': 'false',
                'placeholder': 'www.example.com',
            }),
        }
        labels = {
            'name': _('Name'),
            'description': _('Description'),
            'address': _('Address'),
            'website': _('Website'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['opening_hours'].required = False
        self.fields['opening_hours'].widget = HiddenInput()


class LocationManageDataForm(LocationForm):
    """LocationForm plus the settings that only the management page shows."""

    class Meta(LocationForm.Meta):
        fields = LocationForm.Meta.fields + [
            'facebook_url', 'instagram_url', 'leaderboard_edit_days',
            'show_most_played_games', 'show_stats', 'show_top_gamers',
        ]
        widgets = {
            **LocationForm.Meta.widgets,
            'facebook_url': TextInput(attrs={
                'inputmode': 'url', 'autocapitalize': 'none', 'spellcheck': 'false',
                'placeholder': 'facebook.com/…',
            }),
            'instagram_url': TextInput(attrs={
                'inputmode': 'url', 'autocapitalize': 'none', 'spellcheck': 'false',
                'placeholder': 'instagram.com/…',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['leaderboard_edit_days'].widget.attrs.update({
            'min': Location.LEADERBOARD_EDIT_DAYS_MIN, 'max': Location.LEADERBOARD_EDIT_DAYS_MAX,
        })


class NetworkLogoField(FileField):
    """A logo (a network's, an affiliation's, a sponsor's): the shared image input, removable."""
    widget = ImageInput(attrs={'class': 'sr-only peer', 'accept': 'image/png,image/jpeg,image/webp'})

    def __init__(self, **kwargs):
        kwargs.setdefault('help_text', _('PNG, JPEG or WebP. Up to 2 MB and 2048 pixels per side.'))
        super().__init__(**kwargs)

    def to_python(self, data):
        upload = super().to_python(data)
        if upload is not None:
            validate_network_logo(upload)
        return upload


class BannerForm(ModelForm):
    class Meta:
        model = Banner
        fields = '__all__'

    def clean_cover(self):
        return validate_custom_cover_size(self.cleaned_data.get('cover'))


class BannerChangeListForm(ModelForm):
    """The list only edits a few fields: report errors on the others on the whole row."""
    def add_error(self, field, error):
        known = {*self.fields, NON_FIELD_ERRORS}
        if field is None and hasattr(error, 'error_dict') and not known.issuperset(error.error_dict):
            error = ValidationError([e for errors in error.error_dict.values() for e in errors])
        super().add_error(field, error)


class NetworkForm(ModelForm):
    logo = NetworkLogoField(label=_('National logo'), required=False)

    class Meta:
        model = Network
        fields = ['name', 'logo', 'website', 'is_active']


class LocationNetworkForm(ModelForm, TailwindForm):
    custom_logo = NetworkLogoField(label=_('Custom affiliation logo'), required=False)

    class Meta:
        model = LocationNetwork
        fields = ['local_name', 'custom_logo']


class AddLocationNetworkForm(LocationNetworkForm):
    class Meta(LocationNetworkForm.Meta):
        fields = ['network', *LocationNetworkForm.Meta.fields]

    def __init__(self, *args, location, **kwargs):
        super().__init__(*args, **kwargs)
        network_field = self.fields['network']
        networks = Network.objects.filter(is_active=True)
        # A submitted choice may have been added by another manager since the form was opened.
        network_field.queryset = networks if self.is_bound else networks.exclude(locations=location)
        network_field.empty_label = _('Choose a national network')


class ContactForm(TailwindForm):
    name = CharField(
        label='Nome',
        max_length=100,
        widget=CustomTextInputWidget(placeholder="Nome")
    )
    email = EmailField(
        label='Email',
        widget=CustomEmailWidget(placeholder="nome@esempio.com")
    )
    message = CharField(
        label='Messaggio',
        widget=CustomTextareaWidget(placeholder="Scrivi il tuo messaggio qui...")
    )
    captcha = ReCaptchaField(widget=ReCaptchaV2Checkbox)


class UserNotificationPreferencesForm(ModelForm, TailwindForm):
    """The notification preferences (Account › Notifiche): a switch per topic and channel, saved one
    at a time. It holds only the fields of the sections shown, so a save never resets another; without
    an email address the email ones are disabled and keep their value."""

    EMAIL_FIELDS = ('notification_new_table', 'notification_new_player', 'notification_new_comments',
                    'notification_new_event', 'notification_festival_links')
    MANAGEMENT_FIELDS = ('notification_festival_links',)

    class Meta:
        model = UserProfile
        fields = [
            'notification_new_table', 'push_notification_new_table',
            'notification_new_player', 'push_notification_new_player',
            'notification_new_comments',
            'notification_new_event', 'push_notification_new_event',
            'notification_festival_links',
        ]

    def __init__(self, *args, has_email=True, manages=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.manages = manages
        if not manages:
            for name in self.MANAGEMENT_FIELDS:
                del self.fields[name]
        if not has_email:
            for name in self.EMAIL_FIELDS:
                if name in self.fields:
                    self.fields[name].disabled = True

    def sections(self):
        """The page's sections: a title and its rows, each with its email and push switch (None
        when that channel has none) or `fixed`, for what can't be turned off."""
        def row(title, help_text, email=None, push=None, fixed=None):
            return {'title': title, 'help': help_text, 'field': self[email] if email else None,
                    'field2': self[push] if push else None, 'fixed': fixed}

        new_table_help = _('A location you follow creates a table, or you are added to the new dates of a table.')
        if self.manages:
            new_table_help = format_lazy('{} {}', new_table_help, _(
                'In the locations you manage with stations, also every table without one.'))
        sections = [
            {'title': _('Tables'), 'rows': [
                row(_('New table'), new_table_help, 'notification_new_table', 'push_notification_new_table'),
                row(_('New player'), _('Someone joins a table you play at.'),
                    'notification_new_player', 'push_notification_new_player'),
                row(_('New comments'), _('A digest of the comments at the tables you play at.'),
                    'notification_new_comments'),
            ]},
            {'title': _('Events and festivals'), 'rows': [
                row(_('New event'), _('A location you follow organizes, hosts or sponsors an event, or takes part '
                                      'in a festival.'), 'notification_new_event', 'push_notification_new_event'),
                row(_('Event or festival cancelled'), _('We always tell you: in the app, by email and by push.'),
                    fixed=_('Always')),
            ]},
        ]
        if self.manages:
            sections.append({'title': _('Management'), 'rows': [
                row(_('Festivals and initiatives'), _('A festival invites your event, an initiative asks to join '
                                                      'your festival, or they answer you.'),
                    'notification_festival_links'),
            ]})
        return sections


class OptionalTypeMixin:
    """The type (Event.type, Festival.type) on a form that may not send it: the one it has stays."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'type' in self.fields:
            self.fields['type'].required = False

    def clean_type(self):
        return self.cleaned_data.get('type') or self.instance.type


class EventForm(OptionalTypeMixin, CroppedCoverMixin, ModelForm, TailwindForm):
    latitude = CharField(widget=HiddenInput(), required=False)
    longitude = CharField(widget=HiddenInput(), required=False)

    class Meta:
        model = Event
        fields = ['name', 'type', 'description', 'cover', 'city', 'address', 'latitude', 'longitude', 'phone', 'email']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Optional: left empty, the type's word names the event (clean)
        self.fields['name'].required = False
        self.fields['name'].widget.attrs['placeholder'] = _('Optional: without one, the type names it')
        self.fields['name'].help_text = _('Without a name, the event uses the chosen type.')
        if 'phone' in self.fields:  # not when creating a location's event (OrganizedEventCreateForm)
            _enhance_phone_widget(self.fields['phone'])

    def clean(self):
        data = super().clean()
        kind = data.get('type') or self.instance.type
        name = data.get('name')
        # A name still the word of the type it had follows the type; one typed by hand stays
        if not name or name == self.initial.get('name') == Event.type_word(self.instance.type):
            data['name'] = Event.type_word(kind)
        return data


class EventManageDataForm(EventForm):
    """EventForm plus the settings that only the management page shows."""

    class Meta(EventForm.Meta):
        fields = EventForm.Meta.fields + [
            'leaderboard_enabled', 'tables_mode', 'participation_enabled', 'show_participants',
            'comments_enabled', 'custom_button_title', 'custom_button_subtitle', 'custom_button_url']

    # «Tavoli dell'evento» (Event.tables_mode), shown by locations/_permission_choices.html
    tables_mode = ChoiceField(label=_('Event tables'), choices=Event.TABLES_MODE_CHOICES)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['custom_button_url'].widget.attrs['placeholder'] = 'https://'
        self.initial['tables_mode'] = self.instance.tables_mode
        if not self.instance.organizer_location_id:  # only its table staff creates tables
            self.fields['tables_mode'].choices = [
                choice for choice in Event.TABLES_MODE_CHOICES if choice[0] != Event.TABLES_PARTICIPANTS]

    @property
    def tables_mode_options(self):
        field = self['tables_mode']
        participants = _('Free play: you prepare none, the participants create them and the others book a seat. '
                         'No reminder.')
        if self.instance.organizer_location_id and not self.instance.participants_create_tables:
            members = self.instance.organizer_location.table_creation_permission == Location.PERM_MEMBERS_ONLY
            participants = format_lazy('{} {}', participants, (
                _('Now they cannot create tables: with this choice the members can, as at the location.') if members
                else _('Now they cannot create tables: with this choice anyone can.')))
        helps = {
            Event.TABLES_ORGANIZERS: _('The program is yours, and you are reminded while it has no tables. '
                                       '«Who creates tables» says whether others can add theirs.'),
            Event.TABLES_PARTICIPANTS: participants,
            Event.TABLES_NONE: _('For a fair, or an evening without tables to book. The tables you create, or already '
                                 'created, stay internal: only the managers see them.'),
        }
        return [{'value': value, 'label': label, 'help': helps[value], 'checked': value == field.value()}
                for value, label in self.fields['tables_mode'].choices]

    def save(self, commit=True):
        if 'tables_mode' in self.cleaned_data:
            self.instance.set_tables_mode(self.cleaned_data['tables_mode'])
        return super().save(commit)

    def clean(self):
        cleaned_data = super().clean()
        title = cleaned_data.get('custom_button_title')
        url = cleaned_data.get('custom_button_url')
        if url and not title:
            self.add_error('custom_button_title', _('A button with a link needs a title.'))
        if title and not url and 'custom_button_url' not in self.errors:
            self.add_error('custom_button_url', _('A button with a title needs a link.'))
        return cleaned_data


class CoordinateField(DecimalField):
    """Round to 8 decimals (about a millimeter): maps give many more."""
    def __init__(self, **kwargs):
        super().__init__(required=False, **kwargs)

    def to_python(self, value):
        value = super().to_python(value)
        if value is not None and value.is_finite() and value.as_tuple().exponent < -8:
            value = round(value, 8)
        return value

    def widget_attrs(self, widget):
        return {**super().widget_attrs(widget), 'step': 'any'}


class EventVenueForm(ModelForm):
    """Shared venue selection for organized events and festivals."""

    REGISTERED = 'registered'
    MANUAL = 'manual'
    manual_venue_fields = ('venue_name', 'address', 'city', 'latitude', 'longitude')
    venue_fields = ('venue_mode', 'venue_location', 'layout_mode', *manual_venue_fields)

    venue_mode = ChoiceField(
        label=_('Where does it take place?'),
        choices=((REGISTERED, _('Registered location')), (MANUAL, _('Unregistered venue'))),
        widget=RadioSelect(attrs={'class': 'h-4 w-4 shrink-0 accent-primary'}),
        required=False,
    )
    latitude = CoordinateField(min_value=-90, max_value=90, label=_('Latitude'))
    longitude = CoordinateField(min_value=-180, max_value=180, label=_('Longitude'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['venue_location'].widget = LocationPickerWidget(button_label=_('Find a venue'))
        if self.is_bound:
            self.data = self.data.copy()
            mode_key = self.add_prefix('venue_mode')
            location_key = self.add_prefix('venue_location')
            manual_keys = [self.add_prefix(name) for name in self.manual_venue_fields]
            if mode_key not in self.data:
                # Accept forms that were open before the mode control was added.
                self.data[mode_key] = self._mode_for(self.data, location_key, manual_keys)
            self.venue_mode_value = self.data[mode_key]
            if self.venue_mode_value in ('', self.REGISTERED):
                for key in manual_keys:
                    self.data.pop(key, None)
            if self.venue_mode_value in ('', self.MANUAL):
                self.data.pop(location_key, None)
        else:
            self.venue_mode_value = self._mode_for(self.initial, 'venue_location', self.manual_venue_fields)
            self.initial.setdefault('venue_mode', self.venue_mode_value)

    def _mode_for(self, values, location_key, manual_keys):
        if values.get(location_key):
            return self.REGISTERED
        if any(values.get(key) not in (None, '') for key in manual_keys):
            return self.MANUAL
        return ''

    def clean(self):
        data = super().clean()
        if data.get('venue_mode') == self.REGISTERED and 'venue_location' in data:
            venue = data['venue_location']
            if venue is None:
                self.add_error('venue_location', _('Choose a registered location.'))
            elif venue.pk == self.instance.venue_location_id:
                # Some older events use these values when their venue has no address.
                data.update({name: getattr(self.instance, name) for name in self.manual_venue_fields})
            else:
                # ModelForm keeps the stored value of a field with a default that was not submitted,
                # and Event.save() only sets the point from new coordinates.
                self.instance.venue_name = ''
                if hasattr(self.instance, 'point'):
                    self.instance.point = self.instance._meta.get_field('point').get_default()
        return data


class OrganizedEventForm(EventVenueForm, EventManageDataForm):
    """A location's event: its venue (EventVenueForm) and its data. Phone and email are the
    organizers' contacts («Contatti» on its page), whatever the venue, as a festival's."""

    class Meta(EventManageDataForm.Meta):
        fields = ['name', 'type', 'description', 'cover', 'venue_location', 'layout_mode', 'venue_name', 'address', 'city',
                  'latitude', 'longitude', 'phone', 'email', 'leaderboard_enabled', 'tables_mode',
                  'participation_enabled', 'show_participants', 'comments_enabled', 'custom_button_title',
                  'custom_button_subtitle', 'custom_button_url']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            for name in ('layout_mode', 'leaderboard_enabled', 'tables_mode',
                         'participation_enabled', 'show_participants', 'comments_enabled', 'custom_button_title',
                         'custom_button_subtitle', 'custom_button_url'):
                self.fields.pop(name)
        else:
            self.fields['layout_mode'].required = False
            self.fields['layout_mode'].help_text = _(
                'Use the venue layout for on-site events or after approval from the external venue.')

    def clean(self):
        data = super().clean()
        venue = data.get('venue_location')
        if not self.instance.pk:
            self.instance.layout_mode = (
                Event.LayoutMode.VENUE if venue and venue.pk == self.instance.organizer_location_id
                else Event.LayoutMode.EVENT
            )
        elif data.get('venue_mode') == self.MANUAL:
            data['layout_mode'] = Event.LayoutMode.EVENT
        else:
            if data.get('layout_mode') == '':
                data['layout_mode'] = self.instance.layout_mode
            # Moving to another location while keeping the venue layout: the new venue's needs its
            # approval (cleared on the move), so the event takes its own, as with an unregistered
            # venue. Asking for the venue layout of an external location still fails, below.
            if (venue and venue.pk != self.instance.venue_location_id
                    and venue.pk != self.instance.organizer_location_id
                    and data.get('layout_mode') == self.instance.layout_mode == Event.LayoutMode.VENUE):
                data['layout_mode'] = Event.LayoutMode.EVENT
        if self.instance.is_published and not venue:
            for name in ('venue_name', 'address', 'latitude', 'longitude'):
                if data.get(name) in (None, ''):
                    self.add_error(name, _('Required for a public venue.'))
        return data


class OrganizedEventCreateForm(EventForm):
    """Creating a location's event. Most are one evening at the location itself, so the event
    takes place there, with its tables and its game library (organized_event_create sets them);
    the management pages change the venue and the layout (OrganizedEventForm) or the catalog
    (EventLibrarySettingsForm)."""

    #: No venue to choose here (location_event_form.html lists the other fields), and so no contacts:
    #: they serve an unregistered venue only
    venue_fields = ()
    latitude = None
    longitude = None

    class Meta(EventForm.Meta):
        fields = ['name', 'type', 'description', 'cover']


class EventDuplicateForm(DuplicateDatesForm, OrganizedEventCreateForm):
    """The event form of the duplicate page: the first day of each copy, and the details a copy
    may change; the rest is copied as it is (services.duplication)."""
    too_many_dates = _("You can create at most %(max)d events at once.")


class SponsorForm(ModelForm, TailwindForm):
    logo = NetworkLogoField(label=_('Logo'), required=False)

    class Meta:
        model = Sponsor
        fields = ('name', 'logo', 'website')



class FestivalForm(OptionalTypeMixin, CroppedCoverMixin, EventVenueForm, TailwindForm):
    class Meta:
        model = Festival
        fields = ('name', 'type', 'description', 'cover', 'website', 'facebook_url', 'instagram_url', 'phone', 'email',
                  'participation_enabled', 'show_participants', 'venue_location', 'venue_name', 'address', 'city',
                  'latitude', 'longitude')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _enhance_phone_widget(self.fields['phone'])


class LinkEventToFestivalForm(TailwindForm):
    event = ModelChoiceField(queryset=Event.objects.none(), label=_('Event to link or invite'))

    def __init__(self, festival, queryset, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['event'].queryset = queryset
        self.fields['event'].widget = LinkableEventPickerWidget(festival)


class RequestFestivalLinkForm(TailwindForm):
    festival = ModelChoiceField(queryset=Festival.objects.none(), label=_('Festival'))

    def __init__(self, event, queryset, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['festival'].queryset = queryset
        self.fields['festival'].widget = FestivalPickerWidget(event)


class FestivalInitiativeCreateForm(OrganizedEventCreateForm):
    """Create an event directly for a festival, inheriting its venue and picking from its days to come."""

    organizer_location = ModelChoiceField(
        queryset=Location.objects.none(),
        label=_('Organizing location'),
        required=True,
    )
    dates = ModelMultipleChoiceField(
        queryset=FestivalDate.objects.none(),
        widget=CheckboxSelectMultiple(),
        label=_('Dates'),
        error_messages={'required': _('Select at least one date.')},
    )

    def __init__(self, *args, days, locations, use_location_picker=False, **kwargs):
        """`days`: the festival's days still to come, all ticked to begin with."""
        super().__init__(*args, **kwargs)
        self.fields['organizer_location'].queryset = locations
        if use_location_picker:
            self.fields['organizer_location'].widget = LocationPickerWidget(
                button_label=_('Select organizing location'),
            )
        elif locations.count() == 1:
            self.fields['organizer_location'].initial = locations.first()
        self.fields['dates'].queryset = days
        if not self.is_bound:
            self.fields['dates'].initial = list(days.values_list('pk', flat=True))


class EventDateForm(TailwindForm):
    date = DateField(widget=DateInput(), input_formats=['%Y-%m-%d'], label=_('Date'))
    opening_time = TimeField(widget=TimeInput(), required=False, initial=datetime.time(10, 0),
                             label=_('Opening time'))
    closing_time = TimeField(widget=TimeInput(), required=False, initial=datetime.time(21, 0),
                             label=_('Closing time'))


class EventDateTimesForm(ModelForm, TailwindForm):
    class Meta:
        model = EventDate
        fields = ['opening_time', 'closing_time']
        widgets = {'opening_time': TimeInput(), 'closing_time': TimeInput()}


class PlayAreaForm(ModelForm, TailwindForm):
    class Meta:
        model = PlayArea
        fields = ['name']

    def __init__(self, *args, event=None, location=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event
        self.location = location

    def clean_name(self):
        # (event, name) and (location, name) are unique: check here, otherwise a
        # duplicate name blows up as an IntegrityError on save.
        name = self.cleaned_data.get('name')
        if name and (self.event is not None or self.location is not None):
            if self.event is not None:
                qs = PlayArea.objects.filter(event=self.event, name=name)
            else:
                qs = PlayArea.objects.filter(location=self.location, name=name)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise ValidationError(_('An area with this name already exists.'))
        return name


class EventTableCategoryForm(ModelForm, TailwindForm):
    class Meta:
        model = EventTableCategory
        fields = ['name']


class PhysicalTableForm(ModelForm, TailwindForm):
    class Meta:
        model = PhysicalTable
        fields = ['name', 'play_area', 'is_visible']

    def __init__(self, *args, event=None, location=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event
        self.location = location
        if location is None:
            self.fields.pop('is_visible')
        if event is not None:
            # Set event on the instance so ModelForm.validate_unique() can check
            # the (event, name) unique_together constraint at validation time,
            # instead of letting a duplicate name blow up as an IntegrityError.
            self.instance.event = event
            self.fields['play_area'].queryset = PlayArea.objects.filter(event=event)
        elif location is not None:
            self.instance.location = location
            self.fields['play_area'].queryset = PlayArea.objects.filter(location=location)
        else:
            self.fields['play_area'].queryset = PlayArea.objects.none()
        self.fields['play_area'].label_from_instance = lambda a: a.name
        self.fields['play_area'].required = False

    def clean_name(self):
        name = self.cleaned_data.get('name')
        if name and self.event is not None:
            qs = PhysicalTable.objects.filter(event=self.event, name=name)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise ValidationError(_('A station with this name already exists for this event.'))
        elif name and self.location is not None:
            qs = PhysicalTable.objects.filter(location=self.location, name=name)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise ValidationError(_('A station with this name already exists for this location.'))
        return name


#: Characters to type before the user search runs (shared with the user picker search).
USER_SEARCH_MIN_LENGTH = 2


class AddEventManagerForm(TailwindForm):
    manager = ModelChoiceField(
        queryset=UserProfile.objects.all(),
        label=_('Manager'),
        widget=UserPickerWidget(button_label=_('Select a manager'))
    )


class AddTableCreatorForm(TailwindForm):
    table_creator = ModelChoiceField(
        queryset=UserProfile.objects.all(),
        label=_('Table staff'),
        widget=UserPickerWidget(button_label=_('Select a person'))
    )


class EventTableCreationForm(ModelForm):
    """Who may create tables in an event of a location (`Event.table_creation_access`), as the choices
    of the location's permissions (locations/_permission_choices.html): as the location, first, or
    different for this event. «Soci» not while the location takes no membership requests."""

    class Meta:
        model = Event
        fields = ['table_creation_permission']

    @property
    def options(self):
        location = self.instance.organizer_location
        current = self['table_creation_permission'].value()
        explanations = {
            Location.PERM_MANAGERS_ONLY: _('The managers of %(name)s.') % {'name': location.name},
            Event.TABLE_CREATION_STAFF: _(
                'Also the people in the table staff: volunteers, demonstrators, guest game masters. '
                'Each one runs their own tables.'),
            Location.PERM_MEMBERS_ONLY: _(
                'Also the members of %(name)s with an active membership. Each one runs their own tables.'
            ) % {'name': location.name},
            Location.PERM_ANYONE: _('Anyone with an account. Each one runs their own tables.')
            if location.event_join_permission == Location.PERM_ANYONE else _(
                'Anyone who can join the events of %(name)s: now its members only. Each one runs their own tables.'
            ) % {'name': location.name},
        }
        labels = dict(Event.TABLE_CREATION_CHOICES)
        rule = location.table_creation_permission  # what «As the location» gives now
        labels[Event.TABLE_CREATION_LOCATION] = f'{labels[Event.TABLE_CREATION_LOCATION]} ({labels[rule]})'
        explanations[Event.TABLE_CREATION_LOCATION] = format_lazy(
            '{} {}', explanations[rule], _('If the location changes its permissions, the event follows them.'))
        return [{'value': value, 'label': label, 'help': explanations[value], 'checked': value == current,
                 'heading': _('Different for this event') if value == Location.PERM_MANAGERS_ONLY else None,
                 'disabled': value == Location.PERM_MEMBERS_ONLY and not location.enable_membership
                 and current != value}
                for value, label in labels.items()]

    def clean_table_creation_permission(self):
        value = self.cleaned_data['table_creation_permission']
        if (value == Location.PERM_MEMBERS_ONLY and not self.instance.organizer_location.enable_membership
                and self.initial.get('table_creation_permission') != value):
            raise ValidationError(_('Turn on membership requests first: without them nobody can become a member.'))
        return value


class AddSponsorLocationForm(TailwindForm):
    location = ModelChoiceField(
        queryset=Location.objects.all(),
        label=_('Location'),
        widget=LocationPickerWidget(),
    )


class AddLocationManagerForm(TailwindForm):
    """Form for adding a manager to a location"""
    manager = ModelChoiceField(
        queryset=UserProfile.objects.all(),
        label=_('Manager'),
        widget=UserPickerWidget(button_label=_('Select a manager'))
    )


class TransferOwnershipForm(TailwindForm):
    """Form for transferring location ownership"""
    new_owner = ModelChoiceField(
        queryset=UserProfile.objects.all(),
        label=_('New Owner'),
        widget=UserPickerWidget(button_label=_('Select the new owner'))
    )
    add_as_manager = BooleanField(
        required=False,
        label=_('Add me as manager after transfer'),
        widget=CustomCheckboxInputWidget()
    )


class AddTablePlayerForm(TailwindForm):
    """Form for adding a player to a table"""
    player = ModelChoiceField(
        queryset=UserProfile.objects.all(),
        label=_('Gamer'),
        widget=UserPickerWidget(button_label=_('Select a gamer'))
    )

    def __init__(self, *args, table=None, **kwargs):
        super().__init__(*args, **kwargs)
        if table is not None:
            widget = self.fields['player'].widget
            # Don't offer the players already at the table (AddTablePlayerView
            # still reports them if posted)
            widget.exclude_ids = list(table.players.values_list('pk', flat=True))
            if table.location and member_profiles(table.location).exists():
                # user_search_view narrows to the members of the table's location
                widget.filter_param = urlencode({'members_of_table': table.slug})
                widget.filter_label = _('Search only among the members of the association')


#: Personal-data fields shared by the manager-facing and member-facing forms.
MEMBER_PERSONAL_DATA_FIELDS = [
    'fiscal_code', 'id_document_number', 'birth_date', 'birth_place', 'nationality',
    'address', 'zip_code', 'city', 'province',
]


class UniqueMemberMixin:
    """Form errors for what is unique among the members of a location: its constraints
    include `location`, which these forms leave out, so Django does not check them."""

    duplicate_fiscal_code_message = _('Another member of this location already has this fiscal code.')

    def __init__(self, *args, location=None, **kwargs):
        super().__init__(*args, **kwargs)
        if location is not None:
            self.instance.location = location

    def clean(self):
        cleaned_data = super().clean()
        others = Member.objects.filter(location_id=self.instance.location_id).exclude(pk=self.instance.pk)
        # Compared as Member.save() stores it
        fiscal_code = (self.cleaned_data.get('fiscal_code') or '').strip().upper()
        if fiscal_code and others.filter(fiscal_code=fiscal_code).exists():
            self.add_error('fiscal_code', self.duplicate_fiscal_code_message)
        user_profile = self.cleaned_data.get('user_profile')
        if user_profile and others.filter(user_profile=user_profile).exists():
            self.add_error('user_profile', _('This user is already linked to another member of this location.'))
        return cleaned_data


class MemberPersonalDataFieldsMixin(UniqueMemberMixin):
    """Splits a member form in two, so templates can collapse the personal data."""

    @property
    def main_fields(self):
        return [self[name] for name in self.fields
                if name not in self.personal_names and name not in self.apart_fields]

    @property
    def personal_fields(self):
        return [self[name] for name in self.personal_names]

    #: Personal data shown with the main fields, not collapsed.
    shown_fields = ()
    #: Fields the template renders on its own.
    apart_fields = ()

    @property
    def personal_names(self):
        return [name for name in MEMBER_PERSONAL_DATA_FIELDS
                if name in self.fields and name not in self.shown_fields]

    @property
    def personal_data_expanded(self):
        """Keep the block open when it already has something to show."""
        return any(field.value() or field.errors for field in self.personal_fields)


class MemberForm(MemberPersonalDataFieldsMixin, ModelForm, TailwindForm):
    """Tailwind-styled version of MemberForm for the v2 UI."""
    user_profile = ModelChoiceField(
        queryset=UserProfile.objects.all(),
        required=False,
        label=_('Linked User Profile'),
        widget=UserPickerWidget(button_label=_('Select a user'))
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _enhance_phone_widget(self.fields['phone_number'])

    class Meta:
        from webapp.models import Member
        model = Member
        fields = ['first_name', 'last_name', 'email', 'phone_number'] \
                 + MEMBER_PERSONAL_DATA_FIELDS + ['user_profile']


class MemberPersonalDataForm(MemberPersonalDataFieldsMixin, ModelForm, TailwindForm):
    """
    Personal data a member fills in themselves: the details an association
    needs on the membership form. Used both when requesting a membership and
    when the member later corrects their own data.
    """

    duplicate_fiscal_code_message = _(
        'This fiscal code is already registered at this location. If it is yours, contact its managers.')

    #: So that a phone's browser can offer what it knows about its owner.
    AUTOCOMPLETE = {
        'first_name': 'given-name', 'last_name': 'family-name', 'email': 'email', 'birth_date': 'bday',
        'address': 'address-line1', 'zip_code': 'postal-code', 'city': 'address-level2',
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _enhance_phone_widget(self.fields['phone_number'])
        for name, value in self.AUTOCOMPLETE.items():
            self.fields[name].widget.attrs['autocomplete'] = value

    class Meta:
        model = Member
        fields = ['first_name', 'last_name', 'email', 'phone_number'] + MEMBER_PERSONAL_DATA_FIELDS


#: What a location may upload as a membership document.
MEMBERSHIP_DOCUMENT_MAX_SIZE = 5 * 1024 * 1024  # 5 MB
MEMBERSHIP_DOCUMENT_EXTENSIONS = ('pdf', 'doc', 'docx', 'odt')


class MembershipDocumentForm(ModelForm, TailwindForm):
    """Upload / rename a blank document members have to print and sign."""

    class Meta:
        model = MembershipDocument
        fields = ['name', 'file', 'is_active']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['file'].widget.attrs['class'] = (
            'w-full text-sm text-content-soft file:mr-3 file:rounded-full file:border-0 '
            'file:bg-surface-input file:px-4 file:py-2 file:text-xs file:font-semibold '
            'file:text-content-soft hover:file:bg-surface-alt cursor-pointer'
        )
        self.fields['file'].widget.attrs['accept'] = ','.join(
            f'.{extension}' for extension in MEMBERSHIP_DOCUMENT_EXTENSIONS)
        # Optional on the model, which online documents share.
        self.fields['file'].required = True

    def clean_file(self):
        uploaded = self.cleaned_data.get('file')
        # An unchanged file comes back as a FieldFile with no fresh upload.
        if not uploaded or not hasattr(uploaded, 'content_type'):
            return uploaded
        extension = uploaded.name.rsplit('.', 1)[-1].lower() if '.' in uploaded.name else ''
        if extension not in MEMBERSHIP_DOCUMENT_EXTENSIONS:
            raise ValidationError(
                _("Unsupported file type. Upload a PDF, DOC, DOCX or ODT file."))
        if uploaded.size > MEMBERSHIP_DOCUMENT_MAX_SIZE:
            raise ValidationError(_("The file is too large (max 5 MB)."))
        return uploaded


class OnlineMembershipDocumentForm(ModelForm, TailwindForm):
    """
    Write a document members sign online. The visual editor fills the hidden
    `body` with HTML and `{{key}}` placeholders; only its formatting survives.
    """

    class Meta:
        model = MembershipDocument
        fields = ['name', 'body', 'is_active']
        widgets = {'body': HiddenInput()}

    def clean_body(self):
        from webapp.services import member_documents
        body = member_documents.sanitize_body(self.cleaned_data.get('body'))
        if not strip_tags(body).strip():
            raise ValidationError(_("Write the text of the document."))
        if len(body) > member_documents.BODY_MAX_LENGTH:
            raise ValidationError(_("The text is too long."))
        return body

    def save(self, commit=True):
        self.instance.kind = MembershipDocument.ONLINE
        return super().save(commit)


class SignMembershipDocumentForm(UniqueMemberMixin, ModelForm, TailwindForm):
    """
    The member's data an online document asks for, the drawn signature and the
    acceptance of the text. Saving it updates the member record, like the
    membership request form does.
    """
    duplicate_fiscal_code_message = MemberPersonalDataForm.duplicate_fiscal_code_message

    signature = CharField(widget=HiddenInput(), required=False)
    accept = BooleanField(label=_('I have read the document and I accept it'))

    class Meta:
        model = Member
        fields = ['first_name', 'last_name', 'email', 'phone_number'] + MEMBER_PERSONAL_DATA_FIELDS

    def __init__(self, *args, document, **kwargs):
        super().__init__(*args, **kwargs)
        from webapp.services import member_documents
        used = member_documents.member_fields_for(document)
        for name in list(self._meta.fields):
            if name not in used:
                del self.fields[name]
        # What the association asks for is required, except the identifiers a
        # member may not have (no Italian fiscal code, no ID card at hand).
        for name in used:
            self.fields[name].required = name not in member_documents.OPTIONAL_MEMBER_FIELDS
        fields = {name: self.fields[name] for name in used}

        # A guardian signing for a minor gives the minor's data too.
        self.asks_minor = member_documents.MINOR in member_documents.used_placeholders(document.body)
        if self.asks_minor:
            fields['for_minor'] = BooleanField(
                required=False, label=_("I'm signing for a minor, as parent or guardian"))
            for name in member_documents.MINOR_FIELDS:
                model_field = Member._meta.get_field(name)
                form_field = model_field.formfield(required=False)
                form_field.label = model_field.verbose_name
                fields[f'minor_{name}'] = form_field

        # One yes/no question per field, worded by the paragraph around it.
        self.consent_labels = member_documents.consent_labels(document.body)
        for index, label in enumerate(self.consent_labels):
            fields[f'consent_{index}'] = ChoiceField(
                label=label, choices=[('yes', _('Yes')), ('no', _('No'))], widget=RadioSelect,
                error_messages={'required': _("Choose yes or no.")})

        fields['signature'] = self.fields['signature']
        fields['accept'] = self.fields['accept']
        self.fields = fields
        # Restyle the fields added after TailwindForm.__init__ ran.
        for name, field in self.fields.items():
            if name.startswith('minor_'):
                widget_class = DateInput if isinstance(field, DateField) else TextInput
                attrs = {'class': _TW_INPUT}
                if widget_class is DateInput:
                    field.widget = DateInput(format='%Y-%m-%d', attrs={**attrs, 'type': 'date'})
                else:
                    field.widget = TextInput(attrs=attrs)
            elif name == 'for_minor':
                field.widget.attrs['class'] = 'w-4 h-4 rounded border-divider text-blue-600 focus:ring-blue-500'
        if 'phone_number' in self.fields:
            _enhance_phone_widget(self.fields['phone_number'])

    @property
    def data_fields(self):
        return [self[name] for name in self.fields
                if name not in ('signature', 'accept', 'for_minor')
                and not name.startswith(('minor_', 'consent_'))]

    @property
    def data_missing(self):
        """The details need the signer's attention: one is missing or wrong."""
        return any(field.errors or (field.field.required and not field.value()) for field in self.data_fields)

    @property
    def minor_fields(self):
        return [self[name] for name in self.fields if name.startswith('minor_')]

    @property
    def consent_fields(self):
        return [self[name] for name in self.fields if name.startswith('consent_')]

    def clean(self):
        cleaned = super().clean()
        if self.asks_minor and cleaned.get('for_minor'):
            for name in self.fields:
                if name.startswith('minor_') and name != 'minor_fiscal_code' and not cleaned.get(name):
                    self.add_error(name, _("This field is required."))
        return cleaned

    def consents(self):
        return [self.cleaned_data[f'consent_{index}'] == 'yes' for index in range(len(self.consent_labels))]

    def minor(self):
        if not (self.asks_minor and self.cleaned_data.get('for_minor')):
            return None
        from webapp.services import member_documents
        return {name: self.cleaned_data.get(f'minor_{name}') for name in member_documents.MINOR_FIELDS}

    def clean_signature(self):
        from webapp.services import member_documents
        try:
            return member_documents.decode_signature(self.cleaned_data.get('signature'))
        except ValueError:
            raise ValidationError(_("Sign in the box before confirming."))


class MembershipRequestForm(MemberPersonalDataForm):
    """
    Form for a logged-in user to request a membership for a location. What the
    location's online `documents` use is asked here, once: the signing page then
    has nothing left to ask.
    """
    apart_fields = ('notes', 'follow_location')
    notes = CharField(
        required=False,
        label=_('Notes'),
        widget=CustomTextareaWidget(placeholder=_('Optional message to the manager...')),
    )
    follow_location = BooleanField(
        required=False,
        initial=True,
        label=_('Follow this location to get notified of new tables and events'),
    )

    def __init__(self, *args, documents=(), **kwargs):
        super().__init__(*args, **kwargs)
        from webapp.services import member_documents
        used = {name for document in documents if document.is_online
                for name in member_documents.member_fields_for(document)}
        self.shown_fields = tuple(used)
        # Without online documents nothing is required, but the summary is only for
        # who has already given what an association needs.
        needed = used or set(Member.REQUIRED_PERSONAL_DATA_FIELDS)
        self.needed_fields = needed - set(member_documents.OPTIONAL_MEMBER_FIELDS)
        for name in used & self.needed_fields:
            self.fields[name].required = True

    @property
    def show_summary(self):
        """Everything is known already: the page asks to confirm it, not to fill it in."""
        return not self.is_bound and all(
            self[name].value() for name in {'first_name', 'last_name'} | self.needed_fields)

    @property
    def summary(self):
        """(label, value) of the details filled in."""
        from webapp.services import member_documents
        return [(field.label, member_documents.format_value(field.value()))
                for field in self.main_fields + self.personal_fields if field.value()]


class ApproveMembershipForm(TailwindForm):
    """Form for a manager to approve a membership, setting start/end dates."""
    start_date = CharField(
        label=_('Start Date'),
        widget=CustomDateInputWidget(),
    )
    end_date = CharField(
        label=_('End Date'),
        widget=CustomDateInputWidget(),
    )
    notes = CharField(
        required=False,
        label=_('Notes'),
        widget=CustomTextareaWidget(),
    )
    # Never required: a member often hands in the signed form later, and that
    # must not stop a manager from approving the membership today.
    signed_document = BooleanField(
        required=False,
        label=_('Signed document received'),
    )


class MembershipEditForm(TailwindForm):
    """Form for a manager to edit an existing membership."""
    status = ChoiceField(
        label=_('Status'),
        choices=Membership.STATUS_CHOICES,
        widget=CustomSelectWidget(),
    )
    start_date = CharField(
        required=False,
        label=_('Start Date'),
        widget=CustomDateInputWidget(),
    )
    end_date = CharField(
        required=False,
        label=_('End Date'),
        widget=CustomDateInputWidget(),
    )
    notes = CharField(
        required=False,
        label=_('Notes'),
        widget=CustomTextareaWidget(),
    )
    signed_document = BooleanField(
        required=False,
        label=_('Signed document received'),
    )

    def clean(self):
        cleaned_data = super().clean()
        status = cleaned_data.get('status')
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        if status == Membership.ACTIVE:
            if not start_date:
                self.add_error('start_date', _('Start date is required when status is Active.'))
            if not end_date:
                self.add_error('end_date', _('End date is required when status is Active.'))
        return cleaned_data


_TW_SELECT = (
    'w-full rounded-xl border border-divider px-4 py-3 text-sm text-content '
    'focus:outline-none focus:ring-2 focus:ring-focus/20 focus:border-focus '
    'bg-surface transition-colors'
)


_TW_CHECKBOX = 'w-4 h-4 rounded border-divider text-link focus:ring-focus'


class _LibraryGameFormMixin:
    """A library entry's form, a location's or an event's: the game its picker shows
    (partials/_library_game_picker.html)."""

    @property
    def selected_game(self):
        """The game to show in the picker, kept when the form has errors."""
        value = str(self['game'].value() or '')
        return Game.objects.filter(pk=value).first() if value.isdigit() else None


class LocationGameForm(_LibraryGameFormMixin, ModelForm, TailwindForm):
    """Form to add/edit a game in a location's library."""
    game = ModelChoiceField(
        queryset=Game.objects.all(),
        label=_('Game'),
        widget=HiddenInput(),  # set by the game search modal (_bgg_game_modal.html)
    )

    class Meta:
        model = LocationGame
        fields = ['game', 'tags', 'ownership', 'owner_member', 'physical_location', 'notes']
        widgets = {
            'tags': CheckboxSelectMultiple(attrs={'class': _TW_CHECKBOX}),
        }

    def __init__(self, *args, location=None, **kwargs):
        self.location = location
        super().__init__(*args, **kwargs)
        membership_enabled = bool(location and location.enable_membership)
        self.archived_duplicate = None

        # owner_member is always visible; set required=False (FK is nullable)
        self.fields['owner_member'].required = False

        if location:
            self.fields['tags'].queryset = location.game_tags.all()
            # Built here: the member search URL depends on the location.
            self.fields['owner_member'].queryset = Member.objects.filter(location=location)
            self.fields['owner_member'].widget = MemberPickerWidget(location)
        if not membership_enabled:
            # Membership not enabled: the picker is shown but disabled.
            self.fields['owner_member'].disabled = True

        # Apply Tailwind classes to Select widgets (TailwindForm skips them)
        for fn in ('ownership', 'physical_location'):
            self.fields[fn].widget.attrs['class'] = _TW_SELECT

    def clean_game(self):
        # `location` is not a form field, so ModelForm skips the
        # (location, game) unique_together check: do it here.
        game = self.cleaned_data.get('game')
        if game and self.location:
            duplicates = LocationGame.objects.filter(location=self.location, game=game)
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            duplicate = duplicates.first()
            if duplicate and duplicate.is_archived:
                self.archived_duplicate = duplicate
                raise ValidationError(_('This game has been withdrawn from the library. Open its entry to restore it.'))
            if duplicate:
                raise ValidationError(_("This game is already in the library."))
        return game

    def clean(self):
        cleaned = super().clean()
        # When the game belongs to the location, no member owner makes sense
        if cleaned.get('ownership') == LocationGame.OWNED_BY_LOCATION:
            cleaned['owner_member'] = None
        if self.instance.pk:
            if 'game' in self.changed_data and self.instance.is_archived:
                self.add_error('game', _('The title of a withdrawn library entry cannot be changed.'))
            if 'game' in self.changed_data and self.instance.loans.exists():
                raise ValidationError(_('A game with loan history cannot be replaced.'))
            if {'ownership', 'physical_location'} & set(self.changed_data):
                if self.instance.loans.filter(returned_at__isnull=True).exists():
                    raise ValidationError(_('Record the return before changing the ownership or physical location.'))
        return cleaned


class LocationGameWithdrawalForm(TailwindForm):
    withdrawn_on = DateField(label=_('Withdrawal date'), initial=timezone.localdate, widget=CustomDateInputWidget())
    withdrawal_reason = ChoiceField(
        label=_('Withdrawal reason'), choices=[('', _('Select a reason')), *LocationGame.WithdrawalReason.choices],
    )
    withdrawal_note = CharField(label=_('Withdrawal note'), required=False, widget=Textarea)

    def clean_withdrawn_on(self):
        withdrawn_on = self.cleaned_data['withdrawn_on']
        if withdrawn_on > timezone.localdate():
            raise ValidationError(_('The withdrawal date cannot be in the future.'))
        return withdrawn_on


class LocationGameLoanForm(TailwindForm):
    member = ModelChoiceField(queryset=Member.objects.none(), label=_('Member'))
    due_date = DateField(label=_('Due date'), widget=CustomDateInputWidget())

    def __init__(self, *args, location, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['member'].queryset = active_members(location)
        self.fields['member'].widget = MemberPickerWidget(location, active_only=True)
        self.initial.setdefault('due_date', default_loan_due_date(location))


class _LibrarySettingsForm(ModelForm, TailwindForm):
    """A library's settings page, a location's or an event's: its fields in `sections`, each a
    title and its field names, shown by partials/_library_settings_form.html."""
    section_fields = ()

    @property
    def sections(self):
        return [(title, [self[name] for name in names if name in self.fields]) for title, names in self.section_fields]


class LocationLibrarySettingsForm(_LibrarySettingsForm):
    """Loans go to members: they need the membership requests on, as the members-only permissions
    (until turned off, when already on). The members' own loans and the borrower's nickname need
    the loans on: the page turns them off with them, and so does saving."""
    section_fields = (
        (_('Visibility'), ('enable_public_games',)),
        (_('Loans'), ('enable_game_loans', 'game_loan_days', 'enable_member_game_loans', 'show_game_loan_borrower')),
    )
    #: The settings that only work with the loans on
    LOAN_DEPENDENT_FIELDS = ('enable_member_game_loans', 'show_game_loan_borrower')

    class Meta:
        model = Location
        fields = ['enable_public_games', 'enable_game_loans', 'game_loan_days', 'enable_member_game_loans',
                  'show_game_loan_borrower']
        labels = {'enable_public_games': _('Public library'), 'enable_game_loans': _('Enable loans to members')}
        help_texts = {
            'enable_public_games': _(
                "Visitors can browse your games from the location page. Owners, members and notes stay private."),
            'enable_game_loans': _('When disabled, managers can still record returns and view loan history.'),
            'enable_member_game_loans': _('Members with a valid membership can confirm pickup themselves.'),
            'show_game_loan_borrower': _('Only members with a valid membership at this location see the nickname.'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.enable_membership and not self.instance.enable_game_loans:
            for name in ('enable_game_loans', *self.LOAN_DEPENDENT_FIELDS):
                self.fields[name].disabled = True

    def clean(self):
        data = super().clean()
        if not data.get('enable_game_loans'):
            for name in self.LOAN_DEPENDENT_FIELDS:
                data[name] = False
        return data


class LocationGamesCSVImportForm(TailwindForm):
    csv_file = FileField(label=_('CSV file'), widget=FileInput(attrs={
        'accept': '.csv,text/csv',
        'class': 'block w-full text-sm text-content-soft file:mr-3 file:rounded-lg file:border-0 '
                 'file:bg-surface-input file:px-3 file:py-2 file:font-semibold file:text-content',
    }))

    def clean_csv_file(self):
        upload = self.cleaned_data['csv_file']
        if upload.size > 5 * 1024 * 1024:
            raise ValidationError(_("The CSV file must be 5 MB or smaller."))
        try:
            text = upload.read().decode('utf-8-sig')
        except UnicodeDecodeError as error:
            raise ValidationError(_("Save the CSV file with UTF-8 encoding and try again.")) from error
        return read_game_library_csv(text)


class LocationMembersSettingsForm(TailwindForm):
    """Settings of a location's member registry (LocationMembersSettingsView)."""
    enable_membership = BooleanField(
        required=False,
        label=_('Membership requests'),
        help_text=_(
            'On: visitors can request a membership from the location page, and members-only '
            'permissions and game loans are available. Off: only managers can add members here.'
        ),
    )


class LocationMembersCSVUploadForm(TailwindForm):
    csv_file = FileField(label=_('CSV file'), widget=FileInput(attrs={
        'accept': '.csv,text/csv',
        'class': 'block w-full text-sm text-content-soft file:mr-3 file:rounded-lg file:border-0 '
                 'file:bg-surface-input file:px-3 file:py-2 file:font-semibold file:text-content',
    }))

    def clean_csv_file(self):
        upload = self.cleaned_data['csv_file']
        if upload.size > MAX_CSV_SIZE_BYTES:
            raise ValidationError(_("The CSV file must be 1 MB or smaller."))
        try:
            text = upload.read().decode('utf-8-sig')
        except UnicodeDecodeError as error:
            raise ValidationError(_("Save the CSV file with UTF-8 encoding and try again.")) from error
        return {'text': text, 'parsed': read_members_csv(text)}


class LocationMembersCSVConfirmForm(TailwindForm):
    """Confirmation step for a members CSV import, with an optional default membership period."""
    import_payload = CharField(widget=HiddenInput())
    default_membership_enabled = BooleanField(
        required=False,
        label=_('Add active membership to rows without a period'),
    )
    default_start_date = DateField(
        required=False,
        label=_('Start Date'),
        widget=CustomDateInputWidget(),
    )
    default_end_date = DateField(
        required=False,
        label=_('End Date'),
        widget=CustomDateInputWidget(),
    )
    default_signed_document = BooleanField(
        required=False,
        label=_('Signed document received'),
    )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('default_membership_enabled'):
            start = cleaned.get('default_start_date')
            end = cleaned.get('default_end_date')
            if not start:
                self.add_error('default_start_date', _('Start date is required when status is Active.'))
            if not end:
                self.add_error('default_end_date', _('End date is required when status is Active.'))
            if start and end and end < start:
                self.add_error('default_end_date', _('End date cannot be earlier than start date.'))
        return cleaned

    def default_membership(self):
        if not self.cleaned_data.get('default_membership_enabled'):
            return None
        return {
            'status': Membership.ACTIVE,
            'start_date': self.cleaned_data['default_start_date'],
            'end_date': self.cleaned_data['default_end_date'],
            'signed_document': bool(self.cleaned_data.get('default_signed_document')),
        }


class BGGCollectionImportForm(TailwindForm):
    """Options applied to every game added by a library import."""
    tag_name = CharField(
        max_length=64, required=False, label=_('Tag for the imported games'),
        widget=TextInput(attrs={'list': 'location-game-tags', 'autocomplete': 'off'}))
    ownership = ChoiceField(choices=LocationGame.OWNERSHIP_CHOICES, initial=LocationGame.OWNED_BY_LOCATION,
                            label=_('Ownership'))
    owner_member = ModelChoiceField(queryset=Member.objects.none(), required=False, label=_('Owner Member'))
    physical_location = ChoiceField(choices=LocationGame.PHYSICAL_LOCATION_CHOICES,
                                    initial=LocationGame.AT_ASSOCIATION, label=_('Physical Location'))

    def __init__(self, *args, location, **kwargs):
        self.location = location
        super().__init__(*args, **kwargs)
        self.fields['owner_member'].queryset = Member.objects.filter(location=location)
        self.fields['owner_member'].widget = MemberPickerWidget(location)
        if not location.enable_membership:
            self.fields['owner_member'].disabled = True
        for fn in ('ownership', 'physical_location'):
            self.fields[fn].widget.attrs['class'] = _TW_SELECT

    def clean_tag_name(self):
        return self.cleaned_data['tag_name'].strip()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('ownership') == LocationGame.OWNED_BY_LOCATION:
            cleaned['owner_member'] = None
        return cleaned


class EventGameForm(_LibraryGameFormMixin, ModelForm, TailwindForm):
    """Form to add/edit a game in an event's library."""
    game = ModelChoiceField(
        queryset=Game.objects.all(),
        label=_('Game'),
        widget=HiddenInput(),  # set by the game search modal (_bgg_game_modal.html)
    )

    class Meta:
        model = EventGame
        fields = ['game', 'tags', 'sponsor_locations']
        widgets = {
            'tags': CheckboxSelectMultiple(attrs={'class': _TW_CHECKBOX}),
            'sponsor_locations': CheckboxSelectMultiple(attrs={'class': _TW_CHECKBOX}),
        }

    def __init__(self, *args, event, **kwargs):
        self.event = event
        super().__init__(*args, **kwargs)
        self.fields['tags'].queryset = event.game_tags.all()
        self.instance.event = event
        self.fields['sponsor_locations'].queryset = event.sponsor_locations.only('id', 'name').order_by('name')

    @property
    def library_games(self):
        """The organizing location's games, listed first in the search modal."""
        return list(
            Game.objects
            .filter(location_games__location_id=self.event.organizer_location_id, location_games__is_archived=False)
            .order_by('name', 'pk')
            .values('id', 'name', 'year_published', 'min_players', 'max_players', 'is_expansion')
        ) if self.event.organizer_location_id else []

    def clean_game(self):
        # `event` is not a form field, so ModelForm skips the (event, game)
        # unique_together check: do it here.
        game = self.cleaned_data['game']
        if self.event.games.filter(game=game).exclude(pk=self.instance.pk).exists():
            raise ValidationError(_("This game is already in the library."))
        return game

    def clean(self):
        data = super().clean()
        game = data.get('game')
        if game:
            # The source follows the game. A title withdrawn after it was selected stays the source.
            titles = LocationGame.objects.filter(location_id=self.event.organizer_location_id, game=game)
            self.instance.source_location_game = titles.filter(
                Q(is_archived=False) | Q(pk=self.instance.source_location_game_id)).first()
        return data


class _GameTagNameMixin:
    """Tag names are unique per library, ignoring case. The owner (event or
    location) is not a form field, so ModelForm skips unique_together: check here."""

    def sibling_tags(self):
        raise NotImplementedError

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        duplicates = self.sibling_tags().filter(name__iexact=name)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise ValidationError(_("A tag with this name already exists."))
        return name


class EventGameTagForm(_GameTagNameMixin, ModelForm, TailwindForm):
    class Meta:
        model = EventGameTag
        fields = ['name', 'show_on_event_page']

    def __init__(self, *args, event, **kwargs):
        self.event = event
        super().__init__(*args, **kwargs)

    def sibling_tags(self):
        return self.event.game_tags.all()


class EventLibrarySettingsForm(_LibrarySettingsForm):
    """An event's: its catalog only when a location organizes it (the location's library or the
    event's selection)."""
    section_fields = (
        (_('Visibility'), ('enable_public_games',)),
        (_('Games'), ('catalog_mode',)),
    )

    class Meta:
        model = Event
        fields = ['enable_public_games', 'catalog_mode']
        help_texts = {
            'enable_public_games': _(
                "Visitors can browse the library from the event page, which also shows the games with a tag "
                "flagged for it."),
            'catalog_mode': _("The organizing location library, with the event selection, or the event selection "
                              "only. Automatic: the location's library when the event takes place there."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.organizer_location_id:
            self.fields.pop('catalog_mode')


class LocationGameTagForm(_GameTagNameMixin, ModelForm, TailwindForm):
    class Meta:
        model = LocationGameTag
        fields = ['name', 'is_public']

    def __init__(self, *args, location, **kwargs):
        self.location = location
        super().__init__(*args, **kwargs)

    def sibling_tags(self):
        return self.location.game_tags.all()


class GuestProfileForm(ModelForm):
    name = CharField(
        widget=TextInput(attrs={
            'placeholder': _("Guest name"),
            'class': 'w-full rounded-xl border border-divider px-4 py-3 text-sm text-content focus:outline-none focus:ring-2 focus:ring-focus/20 focus:border-focus bg-surface transition-colors',
        }),
        label=_("Name"),
        max_length=100,
    )

    class Meta:
        model = GuestProfile
        fields = ['name']


class LocationPermissionsForm(ModelForm):
    class Meta:
        model = Location
        fields = ['table_creation_permission', 'table_join_permission', 'event_creation_permission', 'event_join_permission']

    def __init__(self, data=None, *args, **kwargs):
        if data is not None:
            # Table-only forms already open at deploy can still save their changes.
            data = data.copy()
            location = kwargs.get('instance') or Location()
            for name in ('event_creation_permission', 'event_join_permission'):
                data.setdefault(name, getattr(location, name))
        super().__init__(data, *args, **kwargs)
        # What each choice lets in: the managers (and the owner) always, whatever the choice
        self.labels = {Location.PERM_ANYONE: _('Anyone'), Location.PERM_MEMBERS_ONLY: _('Members and managers'),
                       Location.PERM_MANAGERS_ONLY: _('Owners and managers only')}
        self.explanations = {
            Location.PERM_ANYONE: _('Anyone with an account.'),
            Location.PERM_MEMBERS_ONLY: _('Members with an active membership, and the managers.'),
            Location.PERM_MANAGERS_ONLY: _('The owner and the managers.'),
        }

    def options(self, name):
        """The choices of the permission `name` for the page (locations/_permission_choices.html):
        value, label, what it lets in, whether it is chosen and, for members while the location
        takes no membership requests, why it cannot be (unless it is the current one)."""
        current = self[name].value()
        closed = not self.instance.enable_membership
        explanations = dict(self.explanations)
        if name == 'event_creation_permission':
            explanations[Location.PERM_MEMBERS_ONLY] = _(
                'Members propose an event: it stays a draft until a manager publishes it.')
        # The same order in every group, from the widest: anyone, members and managers, managers only
        order = [Location.PERM_ANYONE, Location.PERM_MEMBERS_ONLY, Location.PERM_MANAGERS_ONLY]
        values = sorted((value for value, _label in self.fields[name].choices if value), key=order.index)
        return [{'value': value, 'label': self.labels[value], 'help': explanations[value],
                 'checked': value == current,
                 'disabled': value == Location.PERM_MEMBERS_ONLY and closed and current != value}
                for value in values]

    # The template reads them as attributes
    table_creation_options = property(lambda self: self.options('table_creation_permission'))
    table_join_options = property(lambda self: self.options('table_join_permission'))
    event_creation_options = property(lambda self: self.options('event_creation_permission'))
    event_join_options = property(lambda self: self.options('event_join_permission'))

    def clean(self):
        data = super().clean()
        if not self.instance.enable_membership:
            for name in self.Meta.fields:
                if data.get(name) == Location.PERM_MEMBERS_ONLY and self.initial.get(name) != Location.PERM_MEMBERS_ONLY:
                    self.add_error(name, _('Turn on membership requests first: without them nobody can become a member.'))
        return data
