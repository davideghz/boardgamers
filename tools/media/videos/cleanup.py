# Deletes the festival festival.mjs creates, so the recording can run again:
# python manage.py shell < tools/media/videos/cleanup.py
from webapp.models import Festival

for festival in Festival.objects.filter(name='Natale in Gioco'):
    print('deleting', festival.slug)
    festival.delete()
