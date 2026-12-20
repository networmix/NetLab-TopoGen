"""Execute the getting-started and shared-duct examples."""

from pathlib import Path

import netlab_model
from netlab_model import Source, ask, model_document, read_model, select, write_model

import netlab_topogen
from netlab_topogen import run

ROOT = Path(__file__).resolve().parents[2]


def _code_block(page, language):
    return page.split(f"```{language}\n", 1)[1].split("\n```", 1)[0]


def _example_with_output(content):
    script, after_script = content.split("```python\n", 1)[1].split("\n```", 1)
    return script, _code_block(after_script, "text") + "\n"


def test_docs_first_network(tmp_path, monkeypatch, capsys):
    page = ROOT / "README.md"
    script, expected_output = _example_with_output(page.read_text(encoding="utf-8"))
    monkeypatch.chdir(tmp_path)
    namespace = {}
    exec(compile(script, str(page), "exec"), namespace)
    assert capsys.readouterr().out == expected_output

    saved = read_model("network.yaml")
    sites = select(saved, {"nodes": "**", "match": {"attrs.role": {"exists": True}}})
    assert sorted(saved.nodes.address(sites.rows)) == ["A/dc", "A/pop[1]", "B/pop[1]"]
    assert {
        (tuple(link["ends"]), link["via"], link["capacity"], link["metric"])
        for link in model_document(saved)["network"]["links"].values()
    } == {
        (("/A/dc", "/A/pop[1]"), "/A/cable:dc:pop%5B1%5D", 100, 1),
        (("/A/pop[1]", "/B/pop[1]"), "/ab", 100, 31),
    }
    assert saved.physical.effective("length").value.decode(
        saved.physical.rows(["ab"])
    ) == [30.125]
    first, second = namespace["record"]
    assert [first["name"], second["name"]] == ["sites", "site_links"]
    assert first["output_digest"] == second["input_digest"]


def test_docs_shared_duct(tmp_path, monkeypatch, capsys):
    page = ROOT / "docs" / "shared-duct.md"
    content = page.read_text(encoding="utf-8")
    script, expected_output = _example_with_output(content)
    source = _code_block(content, "yaml").encode("utf-8")
    (tmp_path / "diamond.yaml").write_bytes(source)
    monkeypatch.chdir(tmp_path)
    calls = []
    requests = []

    def observe_run(recipe, *, steps, start):
        model, record = run(recipe, steps=steps, start=start)
        calls.append((recipe, steps, start, model, record))
        return model, record

    def observe_ask(model, name):
        request = ask(model, name)
        requests.append(request)
        return request

    monkeypatch.setattr(netlab_topogen, "run", observe_run)
    monkeypatch.setattr(netlab_model, "ask", observe_ask)
    exec(compile(script, str(page), "exec"), {})
    assert capsys.readouterr().out == expected_output

    for name, capacity, failed in [
        ("shared", 100, {"a", "b"}),
        ("upgraded", 200, {"a", "b"}),
        ("separated", 100, {"a"}),
    ]:
        model = read_model(f"{name}.yaml")
        document = model_document(model)
        links = document["network"]["links"]
        assert {
            name: (set(link["ends"]), link["capacity"], link["metric"])
            for name, link in links.items()
        } == {
            "a": ({"DC1", "PoP1"}, capacity, 1),
            "b": ({"DC1", "PoP2"}, capacity, 1),
            "c": ({"PoP1", "DC2"}, capacity, 1),
            "d": ({"PoP2", "DC2"}, capacity, 1),
        }
        assert document["physical"]["duct"]["length"] == 3
        assert document["demands"]["sync"]["rate"] == 80
        cases = ask(model, "fit").studies[0].cases
        (actual,) = (
            set(model.links.address(cases.links.targets_at(i)))
            for i, cause in enumerate(cases.causes)
            if cause
        )
        assert actual == failed

    design_recipe = [{"redesign": {"capacity": 100, "carrier": "bypass"}}]
    ((_, design_steps, base, separated, _),) = (
        call for call in calls if call[0] == design_recipe
    )
    assert base.sources == (Source("diamond.yaml", source, False, (), ()),)
    assert write_model(separated) == Path("separated.yaml").read_text(encoding="utf-8")

    continuations = [
        (call, request)
        for call, request in zip(calls, requests, strict=True)
        if "set_scale" in call[0][0]
    ]
    for (call, request), scale in zip(continuations, (1, 1.5, 1), strict=True):
        recipe, _, start, changed, _ = call
        assert recipe == [{"set_scale": {"scale": scale}}]
        assert start is separated
        assert request.model is changed
        assert request.question == "fit"
        assert request.scale == scale

    middle, _ = continuations[1]
    question_recipe, question_steps, _, continued_b, (continued_question,) = middle
    rebuilt, (_, rebuilt_question) = run(
        design_recipe + question_recipe,
        steps=design_steps | question_steps,
        start=read_model("diamond.yaml"),
    )
    assert write_model(rebuilt) == write_model(continued_b)
    assert rebuilt.sources == continued_b.sources
    assert rebuilt.places == continued_b.places
    assert rebuilt_question == continued_question
