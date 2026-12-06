def can_read(user, doc):
    if user is None:
        raise PermissionError("anonymous")
    if doc.get("archived"):
        return False
    return True
