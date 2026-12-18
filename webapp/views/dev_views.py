"""The developer pages under /dev/: their list, their URLs and the index at /dev/. A new page goes
in PAGES and nowhere else: that gives it its URL, its entry in the index and its protections."""
from functools import wraps
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404
from django.shortcuts import render
from django.urls import path
from meta.views import Meta

from webapp.views import static_page_views


def activity_comparison(request):
    """Serve the same self-contained snapshot as the offline review, outside public static files."""
    preview = Path(__file__).resolve().parents[1] / 'data' / 'activity_comparison.html'
    return FileResponse(preview.open('rb'), content_type='text/html; charset=utf-8')


# (path under /dev/, view, URL name, title, description); not translated on purpose
PAGES = [
    ('ui/', static_page_views.ui_gallery, 'dev-ui',
     'Componenti UI', "Tutti i componenti dell'interfaccia, nel tema chiaro e in quello scuro."),
    ('personas/', static_page_views.ui_personas_view, 'dev-personas',
     'Persone demo', 'Entra con un clic come uno degli utenti demo, o esci per vedere il sito da visitatore.'),
    ('activity-comparison/', activity_comparison, 'dev-activity-comparison',
     'Attività prima e dopo', 'Confronta tavoli, eventi, manifestazioni e ricerca su telefono e desktop.'),
    # TEMP: next activities with images
    ('home-options/', static_page_views.home_options, 'dev-home-options',
     'Home: prossime attività', '«Le tue prossime attività» con e senza immagini. Serve entrare come persona demo.'),
    # TEMP: the home's events in FullCalendar
    ('calendar/', static_page_views.activity_calendar, 'dev-calendar',
     'Calendario eventi', 'Gli eventi della home in un calendario FullCalendar.'),
    # TEMP: a table's page with a banner
    ('table-proposal/', static_page_views.table_proposal, 'dev-table-proposal',
     'Pagina del tavolo con banner', "La pagina di un tavolo con un banner come quello dell'evento."),
]


def dev_page(view):
    """DEBUG only, and kept out of the search engines. The header covers every kind of response
    (the calendar answers JSON too). No robots.txt rule: it would
    stop the crawlers from reading the header, and make /dev/ public."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not settings.DEBUG:
            raise Http404
        response = view(request, *args, **kwargs)
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response
    return wrapper


def index(request):
    return render(request, 'dev/index.html', {
        'pages': [{'name': name, 'title': title, 'description': description}
                  for _route, _view, name, title, description in PAGES],
        'meta': Meta(title='Pagine di prova'),
    })


urlpatterns = [
    path('', dev_page(index), name='dev-index'),
    *(path(route, dev_page(view), name=name) for route, view, name, _title, _description in PAGES),
]
