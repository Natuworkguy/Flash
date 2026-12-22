# pylint: disable=C0114,C0115,C0116

import pytest

from flash import bringover, memory, sparks, web, workbench, workspace


def two_projects(tmp_path):
    front = tmp_path / "front"
    back = tmp_path / "back"
    docs = tmp_path / "docs"
    for folder in (front, back, docs):
        folder.mkdir()
    one = workspace.create_project("Front", str(front), "Use pnpm.",
                                   folders=[str(docs)])
    two = workspace.create_project("Back", str(back), "Use uv.")
    return one, two


def merge(session, source, into, **more):
    return web.command(session, {"name": "project-merge", "arg": source,
                                 "into": into, **more})


def test_folders_and_instructions_join(tmp_path):
    one, two = two_projects(tmp_path)

    made = workspace.merge_projects(one.id, two.id)

    assert made.path == two.path
    assert made.folders == [one.path, *one.folders]
    assert made.instructions == "Use uv.\n\nFrom Front:\nUse pnpm."
    assert [p.id for p in workspace.projects()] == [two.id]
    # Its folders are still on disk.
    assert (tmp_path / "front").is_dir()


def test_same_instructions_are_not_doubled(tmp_path):
    one, two = two_projects(tmp_path)
    workspace.update_project(one.id, instructions="Use uv.")

    assert workspace.merge_projects(one.id, two.id).instructions == "Use uv."


def test_a_merge_that_cannot_fit_changes_nothing(tmp_path):
    one, two = two_projects(tmp_path)
    workspace.update_project(one.id, instructions="x" * 5000)
    workspace.update_project(two.id, instructions="y" * 5000)

    with pytest.raises(workspace.WorkspaceError, match="instructions"):
        workspace.merge_projects(one.id, two.id)
    assert len(workspace.projects()) == 2
    with pytest.raises(workspace.WorkspaceError):
        workspace.merge_projects(one.id, one.id)


def test_too_many_folders_is_refused(tmp_path):
    one, two = two_projects(tmp_path)
    extra = []
    for i in range(workspace.MAX_FOLDERS):
        folder = tmp_path / f"more{i}"
        folder.mkdir()
        extra.append(str(folder))
    workspace.update_project(two.id, folders=extra)

    with pytest.raises(workspace.WorkspaceError, match="folders"):
        workspace.merge_projects(one.id, two.id)
    assert len(workspace.projects()) == 2


def test_memory_moves_with_its_history(tmp_path):
    one, two = two_projects(tmp_path)
    theirs, ours = memory.project_path(one.id), memory.project_path(two.id)
    memory.add_memory("Builds with make", theirs)
    memory.add_memory("Deploys on Fridays", theirs)
    memory.add_memory("deploys on fridays", ours)

    workspace.merge_projects(one.id, two.id)

    assert memory.list_memory(ours) == ["deploys on fridays",
                                        "Builds with make"]
    assert not theirs.exists()
    assert len(memory.usage(ours)) == 2


def test_the_page_merges_chats_sparks_and_tasks(tmp_path):
    one, two = two_projects(tmp_path)
    third = workspace.create_project("Docs", str(tmp_path / "docs"))
    session = web.Session()

    inside = session.new_chat(one.id)
    inside.log.append({"role": "user", "text": "hi"})
    inside.worktree = "/somewhere/tree"
    inside.updated = 123.0
    session.save(inside)
    inside.updated = 123.0
    both = session.new_chat(two.id)
    both.also = [one.id, third.id]
    both.log.append({"role": "user", "text": "hey"})
    session.save(both)
    elsewhere = session.new_chat(third.id)

    spark = sparks.create("Builder", "Watch the build",
                          project=one.id)
    workbench.task_save({"prompt": "Check CI", "schedule": "every day at 9",
                         "project": one.id})
    memory.add_memory("Front uses Vite", memory.project_path(one.id))

    said = merge(session, one.id, two.id, preview=True)
    assert said["chats"] == 2
    assert said["sparks"] == 1
    assert said["tasks"] == 1
    assert said["memories"] == 1
    assert said["instructions"] is True
    assert len(workspace.projects()) == 3  # a preview changes nothing

    done = merge(session, one.id, two.id)

    assert done["project"]["id"] == two.id
    assert [p.id for p in workspace.projects()] == [two.id, third.id]
    assert inside.projects() == [two.id]
    assert inside.worktree == "/somewhere/tree"
    assert both.projects() == [two.id, third.id]
    assert elsewhere.projects() == [third.id]
    # What was saved says so too, and moving a chat is no change to it.
    saved = {c["id"]: c for c in workspace.load_chats()}
    assert saved[inside.id]["project"] == two.id
    assert saved[inside.id]["updated"] == 123.0
    assert saved[both.id]["also"] == [third.id]
    assert sparks.find(spark.id).project == two.id
    assert [t["project"] for t in workbench.tasks()] == [two.id]
    assert memory.list_memory(memory.project_path(two.id)) == [
        "Front uses Vite"]


def test_the_page_refuses_a_merge_into_nothing(tmp_path):
    one, _ = two_projects(tmp_path)
    session = web.Session()

    with pytest.raises(ValueError):
        merge(session, one.id, "")
    with pytest.raises(ValueError):
        merge(session, one.id, one.id)
    with pytest.raises(ValueError):
        merge(session, "nothere", one.id)


def test_a_spark_on_both_keeps_the_one_once(tmp_path):
    one, two = two_projects(tmp_path)
    spark = sparks.create("Both", "Watch", project=two.id)
    sparks.update(spark.id, projects=[two.id, one.id])

    sparks.move_project(one.id, two.id)

    found = sparks.find(spark.id)
    assert (found.project, found.more_projects) == (two.id, [])


def test_a_team_on_it_moves_too(tmp_path):
    one, two = two_projects(tmp_path)
    team = sparks.create_team("Crew")
    sparks.set_team_project(team.id, one.id)

    sparks.move_project(one.id, two.id)

    assert sparks.find_team(team.id).project == two.id


def test_what_was_brought_over_points_at_the_one_kept(tmp_path):
    one, two = two_projects(tmp_path)
    ledger = bringover._ledger()  # pylint: disable=protected-access
    ledger["projects"]["export:front"] = one.id
    bringover._keep_ledger(ledger)  # pylint: disable=protected-access

    bringover.move_project(one.id, two.id)

    assert bringover._ledger()["projects"] == {  # pylint: disable=W0212
        "export:front": two.id}
