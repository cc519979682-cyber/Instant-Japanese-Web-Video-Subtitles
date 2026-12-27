def test_picks_the_gpu_with_the_most_memory(monkeypatch):
    """Device numbers aren't stable: this list is the test machine after a
    driver update, where the integrated GPU became Vulkan0."""
    from rtsubs import servers

    listing = (
        "Available devices:\n"
        "  Vulkan0: AMD Radeon(TM) Graphics (8133 MiB, 7726 MiB free)\n"
        "  Vulkan1: AMD Radeon RX 6700M (10224 MiB, 9426 MiB free)\n"
    )

    class Done:
        stdout, stderr = listing, ""

    monkeypatch.setattr(servers.subprocess, "run", lambda *a, **k: Done())
    assert servers.pick_device("llama-server") == "Vulkan1"


def test_no_gpu_means_let_llama_cpp_choose(monkeypatch):
    from rtsubs import servers

    class Done:
        stdout, stderr = "Available devices:\n", ""

    monkeypatch.setattr(servers.subprocess, "run", lambda *a, **k: Done())
    assert servers.pick_device("llama-server") == ""
