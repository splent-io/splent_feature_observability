class ObservabilityService:
    """What splent_feature_observability does for the app.

    A service feature has no models, so there is no repository to build on:
    BaseService, which the service of a full feature extends, wraps one.
    init_feature registers this class, and other features reach it with
    service_proxy("ObservabilityService").
    """
