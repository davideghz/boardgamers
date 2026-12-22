from django.db import migrations
from django.utils.text import slugify

# The Help page (/guides/): its topics replace the FAQ categories and group the guides too. Every
# category becomes a topic, with the slug the pages look it up by; «Eventi» and «Tavoli», the
# topics with a page of their own, come first. The FAQ of «Tavoli» get four answers on the
# workflows people ask about. 0148 then drops the categories.

# name_it of the category → the topic: slug, order and, where the glossary has another word, names
TOPICS = {
    'Eventi': {'slug': 'events', 'order': 1, 'name_it': 'Eventi', 'name_en': 'Events'},
    'Sessioni di gioco (tavoli)': {'slug': 'tables', 'order': 2, 'name_it': 'Tavoli', 'name_en': 'Tables'},
    'Per iniziare': {'slug': 'getting-started', 'order': 3, 'name_it': 'Per iniziare', 'name_en': 'Getting started'},
    'Locations e circoli': {'slug': 'locations', 'order': 4, 'name_it': 'Associazioni', 'name_en': 'Locations'},
    'Gestione soci': {'slug': 'members', 'order': 5, 'name_it': 'Gestione soci', 'name_en': 'Member management'},
    'Classifiche': {'slug': 'leaderboards', 'order': 6, 'name_it': 'Classifiche', 'name_en': 'Rankings'},
    'Privacy e dati': {'slug': 'privacy', 'order': 7, 'name_it': 'Privacy e dati', 'name_en': 'Privacy & data'},
}
EVENT_GUIDES = ['first-event', 'recurring-events', 'bigger-event']

TABLE_FAQS = [
    {
        'question_it': 'Chi può creare un tavolo?',
        'question_en': 'Who can create a table?',
        'answer_it': "Lo decide l'associazione: in **Gestisci → Permessi** i gestori scelgono **Chi può creare i "
                     'tavoli**: chiunque abbia un account, come all\'inizio, i soci e i gestori, o solo i gestori.',
        'answer_en': "The location decides: in **Manage → Permissions** its managers choose **Who can create "
                     'tables**: anyone with an account, as at the start, members and managers, or the managers only.',
    },
    {
        'question_it': 'Posso far giocare solo i soci?',
        'question_en': 'Can I let only members join the tables?',
        'answer_it': "Sì: in **Gestisci → Permessi** dell'associazione scegli **Chi può unirsi ai tavoli**. Prima "
                     'attiva le **Richieste di adesione** in **Gestisci → Soci → Impostazioni**.',
        'answer_en': "Yes: in the location's **Manage → Permissions** choose **Who can join tables**. First turn on "
                     '**Membership requests** in **Manage → Members → Settings**.',
    },
    {
        'question_it': 'Come si segnano i risultati di una partita?',
        'question_en': 'How are the results of a game recorded?',
        'answer_it': 'Dall\'inizio della partita, sulla pagina del tavolo: le posizioni le segnano i giocatori, chi '
                     "ha creato il tavolo o i gestori. Si possono cambiare per 2 giorni, o per quanti ne sceglie "
                     "l'associazione, poi la classifica si chiude. Serve che il tavolo abbia un gioco.",
        'answer_en': "From the start of the game, on the table's page: the players, whoever created the table or the "
                     'managers enter the positions. They can be changed for 2 days, or as many as the location '
                     'chooses, then the leaderboard closes. The table needs a game.',
    },
    {
        'question_it': 'Come ripeto un tavolo ogni settimana?',
        'question_en': 'How do I repeat a table every week?',
        'answer_it': 'Sulla pagina del tavolo, **Altro → Duplica**: scegli ogni quanto si ripete e crei fino a 15 '
                     'copie alla volta, anche con gli stessi giocatori.',
        'answer_en': "On the table's page, **More → Duplicate**: choose how often it repeats and create up to 15 "
                     'copies at once, with the same players too.',
    },
]


def _localized(values, fields):
    values = dict(values)
    for field in fields:
        values[field] = values[f'{field}_it']
    return values


def _free_slug(topics, name):
    base = slugify(name) or 'topic'
    slug, n = base, 2
    known = {values['slug'] for values in TOPICS.values()}
    while slug in known or topics.filter(slug=slug).exists():
        slug, n = f'{base}-{n}', n + 1
    return slug


def categories_to_topics(apps, schema_editor):
    alias = schema_editor.connection.alias
    HelpTopic = apps.get_model('webapp', 'HelpTopic')
    FAQ = apps.get_model('webapp', 'FAQ')
    topics = HelpTopic.objects.using(alias)
    for category in apps.get_model('webapp', 'FAQCategory').objects.using(alias).order_by('order', 'pk'):
        values = TOPICS.get(category.name_it) or {
            'slug': _free_slug(topics, category.name_en or category.name_it), 'order': 100 + category.order,
            'name_it': category.name_it, 'name_en': category.name_en}
        topic = topics.filter(slug=values['slug']).first() or topics.create(**_localized(values, ('name',)))
        FAQ.objects.using(alias).filter(category=category).update(topic=topic)
    for values in TOPICS.values():  # «Eventi» comes from 0137; «Tavoli» only where seed_faqs ran
        if values['slug'] in ('events', 'tables') and not topics.filter(slug=values['slug']).exists():
            topics.create(**_localized(values, ('name',)))
    apps.get_model('webapp', 'Guide').objects.using(alias).filter(slug__in=EVENT_GUIDES).update(
        topic=topics.get(slug='events'))
    tables = topics.get(slug='tables')
    faqs = FAQ.objects.using(alias).filter(topic=tables)
    start = max(faqs.values_list('order', flat=True), default=0) + 1
    for order, faq in enumerate(TABLE_FAQS, start=start):
        if not faqs.filter(question_it=faq['question_it']).exists():
            faqs.create(topic=tables, order=order, is_active=True, **_localized(faq, ('question', 'answer')))


def topics_to_categories(apps, schema_editor):
    alias = schema_editor.connection.alias
    FAQCategory = apps.get_model('webapp', 'FAQCategory')
    FAQ = apps.get_model('webapp', 'FAQ')
    FAQ.objects.using(alias).filter(question_it__in=[faq['question_it'] for faq in TABLE_FAQS]).delete()
    names = {values['slug']: name_it for name_it, values in TOPICS.items()}
    for topic in apps.get_model('webapp', 'HelpTopic').objects.using(alias):
        if not topic.faqs.exists():
            continue
        name_it = names.get(topic.slug, topic.name_it)
        category = FAQCategory.objects.using(alias).filter(name_it=name_it).first() or \
            FAQCategory.objects.using(alias).create(name=name_it, name_it=name_it, name_en=topic.name_en,
                                                    order=topic.order)
        topic.faqs.update(category=category)


class Migration(migrations.Migration):

    dependencies = [
        ("webapp", "0146_help_topics"),
    ]

    operations = [migrations.RunPython(categories_to_topics, topics_to_categories)]
