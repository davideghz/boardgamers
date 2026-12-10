from modeltranslation.translator import translator, TranslationOptions

from webapp.models import Banner, FAQCategory, FAQ, Guide


class FAQCategoryTranslationOptions(TranslationOptions):
    fields = ('name',)


class FAQTranslationOptions(TranslationOptions):
    fields = ('question', 'answer')


translator.register(FAQCategory, FAQCategoryTranslationOptions)
translator.register(FAQ, FAQTranslationOptions)


class GuideTranslationOptions(TranslationOptions):
    fields = ('title', 'summary', 'body')
    required_languages = {'default': ('title', 'body')}


translator.register(Guide, GuideTranslationOptions)


class BannerTranslationOptions(TranslationOptions):
    fields = ('title', 'message', 'cover_alt', 'action_label')
    required_languages = {'default': ('message',)}


translator.register(Banner, BannerTranslationOptions)
