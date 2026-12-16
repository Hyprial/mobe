"""Round trip root and associated conversations through an isolated HTTP session."""


def test_group_conversations(http_server):
    def request(method, **params):
        status, _, payload = http_server.request("POST", "/daemon/request/conversations." + method, body=params)
        assert status == 200, payload
        return payload["result"]

    gid = request("create", title="release", members=[], idempotencyKey="root")["groupId"]
    params = dict(groupId=gid, title="release", idempotencyKey="planning")
    child = request("group.create", **params)
    cid = child["conversationId"]
    assert child == request("group.create", **params)
    assert cid != gid and request("get", conversationId=cid)["groupId"] == gid
    assert request("get", conversationId=gid)["canManageMembers"] is True
    assert request("get", conversationId=cid)["canManageMembers"] is False
    rows = request("group.list", groupId=gid)["conversations"]
    assert [row["conversationId"] for row in rows] == [gid, cid]
    status, _, payload = http_server.request(
        "POST", "/daemon/request/conversations.group.create", body={**params, "from": "user:other"}
    )
    assert status == 400 and payload["dispatch"] == "not-dispatched"
    sent = request("post", conversationId=cid, message="plan", summary="plan",
                   idempotencyKey="group-planning-message-01")
    assert [row["message"] for row in request("history", conversationId=cid)["entries"]] == ["plan"]
    assert all(row["messageClass"] == "system" for row in request("history", conversationId=gid)["entries"])
    mid = sent["messageId"]
    assert request("read.mark", conversationId=cid, throughMessageId=mid)["lastReadMessageId"] == mid
    unread = request("unread.list", conversationIds=[gid, cid])["items"]
    assert {row["conversationId"]: row["lastReadMessageId"] for row in unread} == {gid: None, cid: mid}
