class AccountsError(Exception):
    def __init__(self, code, message, status=400, request_id="", platform_code=""):
        self.code, self.message, self.status = code, message, status
        self.request_id, self.platform_code = request_id, platform_code

    def payload(self):
        return {"error": self.code, "message": self.message,
                "request_id": self.request_id, "platform_code": self.platform_code}
