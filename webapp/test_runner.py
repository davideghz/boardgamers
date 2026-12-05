from django.conf import settings
from django.contrib.auth.hashers import get_hashers, get_hashers_by_algorithm
from django.test.runner import DiscoverRunner, ParallelTestSuite


def use_fast_password_hasher():
    """PBKDF2 is slow on purpose, and the tests create many users (factories, seed_ui_personas)."""
    settings.PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
    get_hashers.cache_clear()
    get_hashers_by_algorithm.cache_clear()


class FastParallelTestSuite(ParallelTestSuite):
    # With --parallel, macOS spawns the workers: each one starts from the settings module again.
    # Django calls it on the function, without the suite: no self.
    def process_setup(*args):
        use_fast_password_hasher()


class TestRunner(DiscoverRunner):
    """The test suite's runner (settings.TEST_RUNNER): a fast password hasher, also in the workers
    of --parallel."""
    parallel_test_suite = FastParallelTestSuite

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        use_fast_password_hasher()
