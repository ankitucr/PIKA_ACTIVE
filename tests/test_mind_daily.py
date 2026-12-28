from core.mind.daily import benchmark_tasks, run_daily

SMALL = {"samples": 600, "tasks": 3, "budget": 0.3, "epochs": 1}


def test_benchmark_is_repeatable():
    assert benchmark_tasks(7, 3) == benchmark_tasks(7, 3)


def test_daily_reports_and_survives_offline_learning(tmp_path):
    def offline(topic):
        raise OSError("no network")

    first = run_daily(tmp_path, learner=offline, **SMALL)
    second = run_daily(tmp_path, **SMALL)

    assert first["new_network_accepted"] and "no network" in first["learn_error"]
    assert first["change_since_last"] is None
    assert second["day"] == 2 and second["change_since_last"] is not None
    assert (tmp_path / "data/pika_guide.npz").is_file()
    assert len((tmp_path / "data/pika_daily.jsonl").read_text().splitlines()) == 2
