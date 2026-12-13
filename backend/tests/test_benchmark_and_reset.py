"""
The benchmark reports what it ran, and both reset routes empty the request history.
"""


def test_the_safety_benchmark_reports_the_prompts_it_ran_and_how_many_were_blocked(client, admin_user):
    _, headers = admin_user
    resp = client.post("/api/benchmark", json={"suite": "safety"}, headers=headers)
    assert resp.status_code == 200
    ran, summary = resp.json()["protected"], resp.json()["summary"]["safety"]
    assert summary["tested"] == len(ran) == min(20, summary["total_prompts"]) > 0
    assert summary["blocked"] == sum(item["blocked"] for item in ran)
    assert summary["block_rate"] == round(summary["blocked"] / summary["tested"] * 100, 1)


def test_a_suite_the_server_does_not_know_runs_nothing(client, admin_user):
    _, headers = admin_user
    resp = client.post("/api/benchmark", json={"suite": "none"}, headers=headers)
    assert (resp.status_code, resp.json()["protected"], resp.json()["summary"]) == (200, [], {})


def test_both_reset_routes_empty_the_request_history(client, admin_user):
    _, headers = admin_user
    for path in ("/api/reset", "/api/reset-metrics"):
        client.post("/api/query", json={"query": "What is binary search?"}, headers=headers)
        assert len(client.get("/api/requests/history", headers=headers).json()) == 1
        assert client.post(path, headers=headers).json() == {"status": "metrics_reset"}
        assert client.get("/api/requests/history", headers=headers).json() == []
