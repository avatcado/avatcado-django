from django.test.runner import DiscoverRunner


class RequiredTests(DiscoverRunner):
    def run_suite(self, suite, **kwargs):
        result = super().run_suite(suite, **kwargs)
        if result.testsRun < 43 or result.skipped or result.expectedFailures:
            raise RuntimeError("The required integration suite was incomplete")
        return result
