from splent_framework.blueprints.base_blueprint import create_blueprint
from splent_framework.services.service_locator import register_service

from splent_io.splent_feature_observability.services import ObservabilityService

observability_bp = create_blueprint(__name__)


def init_feature(app):
    from splent_io.splent_feature_observability.observer import start

    # The framework has typed every OBSERVABILITY_* key from the schema by
    # now. start() refuses what no product means (a backend without its DSN
    # in production), then points the errors at the backend and the alerts
    # at the channels the product chose.
    start(app)
    register_service(app, "ObservabilityService", ObservabilityService)


def inject_context_vars(app):
    # A page that tells a visitor something went wrong (the product's
    # 500.html) quotes error_reference(), which whoever runs the site finds
    # in GlitchTip, Sentry or the log.
    return {"error_reference": ObservabilityService.reference}
