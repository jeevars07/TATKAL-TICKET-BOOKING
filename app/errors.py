"""Errors the booking system raises on purpose. Each has an HTTP status for the API."""


class BookingError(Exception):
    status_code = 400
    code = "BOOKING_ERROR"

    def __init__(self, message, booking_id=None):
        super().__init__(message)
        self.message = message
        self.booking_id = booking_id


class ValidationError(BookingError):
    status_code = 400
    code = "VALIDATION_ERROR"


class NotFoundError(BookingError):
    status_code = 404
    code = "NOT_FOUND"


class DuplicateAttemptError(BookingError):
    status_code = 409
    code = "DUPLICATE_ATTEMPT"


class DuplicateBookingError(BookingError):
    status_code = 409
    code = "DUPLICATE_BOOKING"


class SeatsUnavailableError(BookingError):
    status_code = 409
    code = "SEATS_UNAVAILABLE"


class InvalidStateError(BookingError):
    status_code = 409
    code = "INVALID_STATE"


class SystemBusyError(BookingError):
    status_code = 503
    code = "SYSTEM_BUSY"