"""The lists of a location or an event that their managers reorder by dragging
(manage/ordered_items.html): the play areas and the stations of both, an event's table categories.

A kind (AREAS, STATIONS, CATEGORIES) holds the words and the form; a view for an owner sets
`kind`, `owner_field` ('event' or 'location') and `get_owner()`, which also checks who may, and
takes its page, its removal and its order from OrderedItemsView, OrderedItemDeleteView and
OrderedItemsReorderView. The URL names follow the owner and the kind: `event-manage-areas`,
`event-manage-area-delete`, `event-manage-areas-reorder`. `reorder` serves the game tags too.
"""
import json
from dataclasses import dataclass, field

from django.contrib import messages
from django.db.models import Max
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _
from django.views import View
from meta.views import Meta

from webapp.forms import EventTableCategoryForm, PhysicalTableForm, PlayAreaForm
from webapp.views.table_views import remove_layout_resource


def reorder(request, queryset, key='items'):
    """Set `order` on the rows of `queryset` (the owner's: other ids are left alone) from the
    posted JSON {key: [{id, order}, …]}."""
    try:
        for item in json.loads(request.body).get(key, []):
            queryset.filter(pk=item['id']).update(order=item['order'])
    except (ValueError, KeyError, TypeError, AttributeError):
        return JsonResponse({'success': False}, status=400)
    return JsonResponse({'success': True})


@dataclass(frozen=True)
class ItemKind:
    related_name: str  # the owner's rows
    url_one: str  # in the URL names: event-manage-<url_one>-delete, event-manage-<url_many>
    url_many: str
    form_class: type
    title: str
    intro: dict = field(default_factory=dict)  # by owner_field
    list_label: str = ''
    empty: str = ''
    add_label: str = ''
    confirm_remove: str = ''
    added: str = ''
    removed: str = ''
    meta_title: str = ''  # with %(name)s, the owner's
    icon: str = ''
    show_area: bool = False  # a station says its area under its name
    form_takes_owner: bool = True


AREAS = ItemKind(
    'play_areas', 'area', 'areas', PlayAreaForm, _('Play areas'),
    intro={'event': _('Drag to reorder. The order will be reflected on the event page.'),
           'location': _('Drag to reorder. Areas can be assigned to the tables of this location.')},
    list_label=_('Areas'), empty=_('No areas added yet.'), add_label=_('Add area'),
    confirm_remove=_('Remove this area?'), added=_('Play area added.'), removed=_('Play area removed.'),
    meta_title=_('Play areas – %(name)s'), icon='squares',
)
STATIONS = ItemKind(
    'physical_tables', 'station', 'stations', PhysicalTableForm, _('Stations'),
    intro={owner: _('Physical playing stations (e.g. Table 1, 2, 3). Drag to reorder.') for owner in ('event', 'location')},
    list_label=_('Stations'), empty=_('No stations added yet.'), add_label=_('Add station'),
    confirm_remove=_('Remove this station?'), added=_('Station added.'), removed=_('Station removed.'),
    meta_title=_('Stations – %(name)s'), show_area=True,
)
CATEGORIES = ItemKind(
    'table_categories', 'category', 'categories', EventTableCategoryForm, _('Table categories'),
    intro={'event': _("Categories you can assign to the event's tables (e.g. wargames, RPG, retrogaming). Drag to reorder.")},
    list_label=_('Categories'), empty=_('No categories added yet.'), add_label=_('Add category'),
    confirm_remove=_('Remove this category?'), added=_('Category added.'), removed=_('Category removed.'),
    meta_title=_('Table categories – %(name)s'), icon='tag', form_takes_owner=False,
)


class OrderedItemsBase(View):
    kind: ItemKind = None
    owner_field = ''  # 'event' or 'location'

    def get_owner(self):
        """The event or the location, once the user may manage this list (else it raises)."""
        raise NotImplementedError

    def url_name(self, suffix=''):
        prefix = f'{self.owner_field}-manage'
        return {
            'page': f'{prefix}-{self.kind.url_many}', 'delete': f'{prefix}-{self.kind.url_one}-delete',
            'reorder': f'{prefix}-{self.kind.url_many}-reorder',
        }[suffix or 'page']

    def rows(self, owner):
        return getattr(owner, self.kind.related_name).all()


class OrderedItemsView(OrderedItemsBase):
    """The list, to reorder and remove, and the form to add one more at the end."""
    template_name = 'manage/ordered_items.html'
    #: The location's stations: hidden ones say so and have an edit page, and the upcoming games
    #: can be assigned to them
    can_hide = False
    edit_url = assign_url = ''

    def form(self, owner, data=None):
        return self.kind.form_class(data, **({self.owner_field: owner} if self.kind.form_takes_owner else {}))

    def render_page(self, owner, form):
        kind = self.kind
        rows = self.rows(owner)
        page = {
            'title': kind.title, 'intro': kind.intro.get(self.owner_field, ''), 'list_label': kind.list_label,
            'empty': kind.empty, 'add_label': kind.add_label, 'confirm_remove': kind.confirm_remove,
            'icon': kind.icon, 'show_area': kind.show_area, 'can_hide': self.can_hide,
            'back_url': f'{self.owner_field}-manage', 'delete_url': self.url_name('delete'),
            'reorder_url': self.url_name('reorder'), 'edit_url': self.edit_url, 'assign_url': self.assign_url,
        }
        return render(self.request, self.template_name, {
            'owner': owner, 'page': page, 'form': form,
            'items': rows.select_related('play_area') if kind.show_area else rows,
            'meta': Meta(title=kind.meta_title % {'name': owner.name}),
        })

    def get(self, request, *args, **kwargs):
        owner = self.get_owner()
        return self.render_page(owner, self.form(owner))

    def post(self, request, *args, **kwargs):
        owner = self.get_owner()
        form = self.form(owner, request.POST)
        if not form.is_valid():
            return self.render_page(owner, form)
        item = form.save(commit=False)
        setattr(item, self.owner_field, owner)
        item.order = (self.rows(owner).aggregate(m=Max('order'))['m'] or 0) + 1
        item.save()
        messages.success(request, self.kind.added)
        return redirect(self.url_name(), slug=owner.slug)


class OrderedItemDeleteView(OrderedItemsBase):
    """Removes one, unless upcoming sessions still use it (remove_layout_resource says so)."""

    def post(self, request, *args, pk, **kwargs):
        owner = self.get_owner()
        remove_layout_resource(request, self.rows(owner).filter(pk=pk), self.kind.removed)
        return redirect(self.url_name(), slug=owner.slug)


class OrderedItemsReorderView(OrderedItemsBase):
    def post(self, request, *args, **kwargs):
        return reorder(request, self.rows(self.get_owner()))
