"""A stand-in CRM for the demo. Receives signed webhooks, stops messaging a patient on withdrawal, then acks.
Run:  python -m hospitalconsent.mock_crm   (listens on :9001; needs HDP_ACK_URL and the CRM secret)"""
import hashlib
import hmac
import json
import os

import httpx
from fastapi import FastAPI, HTTPException, Request

app = FastAPI(title="Mock CRM")
SECRET = os.environ.get("CRM_SECRET", "")
HDP = os.environ.get("HDP_URL", "http://localhost:8000")
ok_to_message: dict[str, bool] = {}


@app.post("/hook")
async def hook(request: Request):
    body = await request.body()
    want = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    if not SECRET or not hmac.compare_digest(want, request.headers.get("x-hdp-signature", "")):
        raise HTTPException(401, "bad signature")
    e = json.loads(body)
    ok_to_message[e["principal"]] = e["action"] == "granted"
    print(f"CRM: {e['principal']} marketing {'ENABLED' if ok_to_message[e['principal']] else 'STOPPED'} (event #{e['seq']})", flush=True)
    httpx.post(f"{HDP}/api/v1/propagation/{e['propagation_id']}/ack", headers={"Authorization": f"Bearer {SECRET}"}, timeout=8)
    return {"ok": True}


@app.get("/state")
def state():
    return ok_to_message


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=9001)
