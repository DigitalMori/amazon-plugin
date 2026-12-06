from app.core.exceptions import BusinessRuleViolationError


class AmazonNotConfiguredError(BusinessRuleViolationError):
    pass


class AmazonOrderNotImportedError(BusinessRuleViolationError):
    """The order is not an order this plugin imported from Amazon."""


class AmazonShipmentError(BusinessRuleViolationError):
    pass
