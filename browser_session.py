"""Browser transport for the existing Fieldnote engine and SQL reports."""
import json
import secrets
from engine import Engine, Error

db = Engine()
generation = secrets.token_hex(12)


def exchange(message):
    global db, generation
    packet = json.loads(message)
    data = packet.get("payload")
    lost = False
    try:
        if data is None:
            state = db.state()
        else:
            if packet.get("generation") != generation:
                raise Error(409, "Session changed. Reload before continuing.")
            action = data.pop("action", None)
            if action == "reply":
                lost = data.pop("lost")
                if type(lost) is not bool:
                    raise Error(400, "Invalid confirmation option.")
            if action == "reset" and not data:
                db = Engine()
                generation = secrets.token_hex(12)
                state = db.state()
            else:
                state = db.apply(action, data)
        state["generation"] = generation
        if lost:
            raise Error(503, "Confirmation lost. Retry the same reply.")
        return json.dumps([200, state], allow_nan=False)
    except Error as e:
        return json.dumps([e.status, {"error": str(e)}])
    except (KeyError, ValueError, TypeError):
        return json.dumps([400, {"error": "Invalid action body."}])
