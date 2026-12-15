"""Pipeline tools for AYON PureRef integration."""
from __future__ import annotations
import json
import logging
import os
import shutil
from typing import Union

import pyblish.api
from ayon_core.host import HostBase, ILoadHost, IPublishHost, IWorkfileHost
from ayon_core.lib import register_event_callback
from ayon_core.pipeline import (
    AYON_CONTAINER_ID,
    register_creator_plugin_path,
    register_loader_plugin_path,
    registered_host,
)
from ayon_core.pipeline.context_tools import get_global_context

from ayon_pureref import PUREREF_ADDON_ROOT

from .lib import get_workdir, open_pureref_file, save_pureref_file

METADATA_SECTION = "ayon"
PUREREF_SECTION_NAME_CONTEXT = "context"
PUREREF_METADATA_CREATE_CONTEXT = "create_context"
PUREREF_SECTION_NAME_INSTANCES = "instances"
PUREREF_SECTION_NAME_CONTAINERS = "containers"


log = logging.getLogger("ayon.hosts.pureref")


class PureRefHost(HostBase, IWorkfileHost, ILoadHost, IPublishHost):
    name = "pureref"

    @staticmethod
    def show_tools_dialog():
        """Show tools dialog with actions leading to show other tools."""
        show_tools_dialog()

    def install(self):

        plugins_dir = os.path.join(PUREREF_ADDON_ROOT, "plugins")
        publish_dir = os.path.join(plugins_dir, "publish")
        load_dir = os.path.join(plugins_dir, "load")
        create_dir = os.path.join(plugins_dir, "create")

        pyblish.api.register_host("pureref")
        pyblish.api.register_plugin_path(publish_dir)
        register_loader_plugin_path(load_dir)
        register_creator_plugin_path(create_dir)

        register_event_callback(
            "application.launched", self.initial_app_launch
        )
        register_event_callback("application.exit", self.application_exit)

    def get_current_project_name(self) -> Union[str, None]:
        """Get current project name from the current context.

        Returns:
            Union[str, None]: Current project name.
        """
        return self.get_current_context().get("project_name")

    def get_current_folder_path(self) -> Union[str, None]:
        """Get current folder path from the current context.

        Returns:
            Union[str, None]: Current folder path.
        """
        return self.get_current_context().get("folder_path")

    def get_current_task_name(self) -> Union[str, None]:
        """Get current task name from the current context.

        Returns:
            Union[str, None]: Current task name.
        """
        return self.get_current_context().get("task_name")

    def get_current_context(self) -> Union[dict, None]:
        """Get current context data from the current workfile.

        Returns:
            Union[dict, None]: Context data
        """
        context = get_current_workfile_context()
        if not context:
            return get_global_context()

        return context

    def get_current_workfile(self) -> Union[str, None]:  # ruff: ignore[no-self-use]
        """Get current workfile path.

        Returns:
            Union[str, None]: current workfile path.
            If no workfile is opened, returns None.
        """
        if os.getenv("CURRENT_PUR"):
            return os.environ["CURRENT_PUR"]
        return None

    def workfile_has_unsaved_changes(self) -> bool:  # ruff: ignore[no-self-use]
        # No command to check for unsaved changes in PureRef,
        # so we assume there are no unsaved changes.
        return False

    def get_workfile_extensions(self) -> list[str]:  # ruff: ignore[no-self-use]
        return [".pur"]

    def open_workfile(self, filepath):
        """Open current workfile with AYON Plugins."""
        open_pureref_file(filepath)
        os.environ["CURRENT_PUR"] = filepath
        return filepath

    def save_workfile(self, filepath=None):
        prev_filepath = self.get_current_workfile()
        if filepath is None:
            filepath = prev_filepath
        if not filepath:
            return None
        filepath = save_pureref_file(prev_filepath, filepath)
        log.debug(f"Saving pur file: {filepath}")
        copy_ayon_data(filepath)
        os.environ["CURRENT_PUR"] = filepath
        return filepath

    def list_instances(self):
        """Get all AYON instances."""
        # Figure out how to deal with this
        return get_instance_workfile_metadata()

    def write_instances(self, data):
        """Write all AYON instances"""
        return write_workfile_metadata(PUREREF_SECTION_NAME_INSTANCES, data)

    def get_containers(self):
        """Get the data of the containers

        Returns:
            list: the list which stores the data of the containers
        """
        return get_containers()

    def initial_app_launch(self) -> None:  # ruff: ignore[no-self-use]
        """Triggers on launch of the communication server for PureRef.

        Usually this aligns roughly with the start of PureRef.
        """
        context = get_global_context()
        save_current_workfile_context(context)

    def application_exit(self) -> None:  # ruff: ignore[no-self-use]
        """Event action when the application exit"""
        remove_tmp_data()

    def update_context_data(self, data, changes):
        return write_workfile_metadata(PUREREF_METADATA_CREATE_CONTEXT, data)

    def get_context_data(self):
        json_dir = _get_workfile_metadata_dir(PUREREF_METADATA_CREATE_CONTEXT)
        if not json_dir:
            return {}
        json_file = os.path.join(
            json_dir, f"{PUREREF_METADATA_CREATE_CONTEXT}.json"
        )
        if not os.path.exists(json_file):
            return {}
        with open(json_file, "r") as data:
            return json.load(data)


def containerise(
        name: str,
        context: dict,
        namespace: str = "",
        loader: str | None = None,
        containers: list | None = None
    ) -> dict:
    """Imprint a loaded container with metadata.

    Containerisation enables a tracking of version, author and origin
    for loaded assets.

    Args:
        name (str): name
        context (dict): context
        namespace (str, optional): namespace. Defaults to "".
        loader (str, optional): name of the loader. Defaults to None.
        containers (list, optional): existing containers. Defaults to None.

    Returns:
        dict: data
    """
    data = {
        "schema": "ayon:container-2.0",
        "id": AYON_CONTAINER_ID,
        "name": name,
        "namespace": namespace,
        "loader": str(loader),
        "representation": str(context["representation"]["id"]),
        "project_name": context["project"]["name"],
    }
    if containers is None:
        containers = get_containers()

    containers.append(data)

    write_load_metadata(containers)
    return data


def save_current_workfile_context(context: dict) -> None:
    """Save current workfile context data to`.pureref_metadata/{workfile}/key`.

    This persists the current in-memory context to be set for a specific
    workfile on disk. Usually used on save to persist the local sessions'
    workfile context on save.

    The context data includes things like the project name, folder path,
    etc.

    Args:
        context (dict): context data

    """
    return write_context_metadata(PUREREF_SECTION_NAME_CONTEXT, context)


def _get_workfile_metadata_dir(
    metadata_key: str,
    filepath: str | None = None,
) -> str | None:
    """Return metadata directory path for a workfile and key."""
    if filepath is None:
        filepath = registered_host().get_current_workfile()
    if not filepath:
        return None
    workfile_name = os.path.splitext(os.path.basename(filepath))[0].strip()
    return os.path.join(
        get_workdir(), ".pureref_metadata", workfile_name, metadata_key
    ).replace("\\", "/")


def write_context_metadata(metadata_key: str, context: dict) -> None:
    """Write context data into the related json
    which stores in .pureref_metadata/key folder
    in the project work directory.
    The context data includes the project name,
    folder path and task name.

    Args:
        metadata_key (str): metadata key
        context (dict): context data
    """
    work_dir = get_workdir()
    json_dir = os.path.join(
        work_dir, ".pureref_metadata", metadata_key
    ).replace("\\", "/")
    os.makedirs(json_dir, exist_ok=True)
    json_file = f"{json_dir}/{metadata_key}.json"
    if os.path.exists(json_file):
        with open(json_file, "r") as file:
            value = json.load(file)
            if value == context:
                return
    with open(json_file, "w") as file:
        file.write(json.dumps(context))


def write_workfile_metadata(metadata_key: str, data=None) -> None:
    """Function to write workfile metadata(such as creator's context data
    and instance data) in .pureref_metadata/{workfile}/{metadata_key} folder
    This persists the current in-memory instance/creator's context data
    to be set for a specific workfile on disk. Usually used on save to
    persist updating instance data and context data used in publisher.

    Args:
        metadata_key (str): metadata key
        data (list | dict, optional): metadata. Defaults to None.
    """
    if data is None:
        data = []
    json_dir = _get_workfile_metadata_dir(metadata_key)
    if not json_dir:
        return
    os.makedirs(json_dir, exist_ok=True)
    with open(f"{json_dir}/{metadata_key}.json", "w") as file:
        file.write(json.dumps(data))


def get_current_workfile_context() -> dict:
    """Function to get the current context data from the related
    json file in .pureref_metadata/context folder

    The current context data includes thing like project name,
    folder path and task name.

    Returns:
        dict: current context data
    """
    return get_load_context_metadata()


def get_containers():
    """Function to get the container data

    Returns:
        list: list of container data
    """
    output = get_load_workfile_metadata(PUREREF_SECTION_NAME_CONTAINERS)
    if output:
        for item in output:
            if "objectName" not in item and "name" in item:
                members = item["name"]
                if isinstance(members, list):
                    members = "|".join([str(member) for member in members])
                item["objectName"] = members

    return output


def write_load_metadata(data):
    """Write/Edit the container data into the related json file
    ("{subset_name}.json")
    which stores in .pureref_metadata/{workfile}/containers folder.
    This persists the current in-memory containers data
    to be set for updating and switching assets in scene inventory.

    Args:
        data (list): list of container data
    """
    json_dir = _get_workfile_metadata_dir(PUREREF_SECTION_NAME_CONTAINERS)
    if not json_dir:
        return
    os.makedirs(json_dir, exist_ok=True)
    grouped: dict[str, list[dict]] = {}
    for item in data:
        name = item.get("name")
        if name:
            grouped.setdefault(name, []).append(item)
    for name, items in grouped.items():
        json_file = f"{json_dir}/{name}.json"
        with open(json_file, "w") as file:
            file.write(json.dumps(items))


def copy_ayon_data(filepath):
    """Copy any ayon-related data(
        such as instances, create-context, cotnainers)
        from the previous workfile to the new one
        when incrementing and saving workfile.

    Args:
        filepath (str): the workfile path to be saved
    """
    current_filepath = registered_host().get_current_workfile()
    if not current_filepath:
        return
    filename = os.path.splitext(os.path.basename(filepath))[0].strip()
    current_file = os.path.splitext(
        os.path.basename(current_filepath)
    )[0].strip()
    if current_file == filename:
        return
    for name in [PUREREF_METADATA_CREATE_CONTEXT,
                 PUREREF_SECTION_NAME_INSTANCES,
                 PUREREF_SECTION_NAME_CONTAINERS]:
        src_json_dir = _get_workfile_metadata_dir(name, current_filepath)
        if not src_json_dir or not os.path.exists(src_json_dir):
            continue
        dst_json_dir = _get_workfile_metadata_dir(name, filepath)
        if not dst_json_dir:
            continue
        os.makedirs(dst_json_dir, exist_ok=True)
        for fname in os.listdir(src_json_dir):
            if fname.endswith(".json"):
                shutil.copy(
                    f"{src_json_dir}/{fname}", f"{dst_json_dir}/{fname}"
                )


def get_load_context_metadata(
        context_name: str = PUREREF_SECTION_NAME_CONTEXT) -> dict:
    """Get the context data from the related json file
    ("context.json") which stores in .pureref_metadata/context
    folder in the project work directory.

    The context data includes the project name, folder path and
    task name.

    Args:
        context_name (str): name of the context

    Returns:
        dict: context data
    """  # ruff: ignore[missing-blank-line-after-summary]
    file_content = {}
    work_dir = get_workdir()
    json_dir = os.path.join(
        work_dir, ".pureref_metadata", context_name
    ).replace("\\", "/")
    if not os.path.exists(json_dir):
        return file_content
    for fname in os.listdir(json_dir):
        if not fname.endswith(".json"):
            continue
        with open(f"{json_dir}/{fname}", "r") as data:
            content = json.load(data)
            file_content.update(content)
    return file_content


def get_load_workfile_metadata(metadata_key: str) -> list[dict]:
    """Get to load the workfile json metadata(such as
    creator's context data and container data) which stores in
    .pureref_metadata/{workfile}/{metadata_key} folder in the project
    work directory.
    It mainly supports to the metadata_key below:
    PUREREF_METADATA_CREATE_CONTEXT: loading create_context.json where
        stores the data with publish_attributes(e.g. whether the
        optional validator is enabled.)
    PUREREF_SECTION_NAME_CONTAINERS: loading {subset_name}.json where
        includes all the loaded asset data to the PureRef scene.

    Args:
        metadata_key (str): name of the metadata key

    Returns:
        list: list of metadata(create-context data or container data)
    """
    file_content = []
    json_dir = _get_workfile_metadata_dir(metadata_key)
    if not json_dir or not os.path.exists(json_dir):
        return file_content
    for fname in os.listdir(json_dir):
        if not fname.endswith(".json"):
            continue
        with open(f"{json_dir}/{fname}", "r") as data:
            content = json.load(data)
            file_content.extend(content)
    return file_content


def imprint(container: dict, representation_id: str) -> None:
    """Function to update the container data from
    the related json file in .pureref_metadata/{workfile}/container
    when updating or switching asset(s)

    Args:
        container (dict): container
        representation_id (str): representation id
    """
    name = container["objectName"]
    json_dir = _get_workfile_metadata_dir(PUREREF_SECTION_NAME_CONTAINERS)
    if not json_dir or not os.path.exists(json_dir):
        return
    js_fname = next((jfile for jfile in os.listdir(json_dir)
                     if jfile.endswith(f"{name}.json")), None)
    if js_fname:
        json_path = f"{json_dir}/{js_fname}"
        with open(json_path, "r") as file:
            old_container_data = json.load(file)

        for item in old_container_data:
            item["representation"] = representation_id
        with open(json_path, "w") as file:
            file.write(json.dumps(old_container_data))


def get_instance_workfile_metadata() -> list[dict]:
    """Get instance data from the related metadata json("instances.json")
    which stores in .pureref_metadata/{workfile}/instances folder
    in the project work directory.

    Instance data includes the info like the workfile instance
    and any instances created by the users for publishing.

    Returns:
        list[dict]: instance data
    """
    file_content = []
    json_dir = _get_workfile_metadata_dir(PUREREF_SECTION_NAME_INSTANCES)
    if not json_dir or not os.path.exists(json_dir):
        return file_content
    for fname in os.listdir(json_dir):
        if not fname.endswith(".json"):
            continue
        with open(f"{json_dir}/{fname}", "r") as data:
            file_content.extend(json.load(data))

    return file_content


def remove_container_data(name: str) -> None:
    """Function to remove the specific container data from
    {subset_name}.json in .pureref_metadata/{workfile}/containers folder

    Args:
        name (str): object name stored in the container
    """
    json_dir = _get_workfile_metadata_dir(PUREREF_SECTION_NAME_CONTAINERS)
    if not json_dir or not os.path.exists(json_dir):
        return
    json_file = next(
        (jfile for jfile in os.listdir(json_dir) if jfile == f"{name}.json"),
        None,
    )
    if json_file:
        os.remove(f"{json_dir}/{json_file}")


def remove_tmp_data() -> None:
    """Remove all temporary data which is created by AYON without
    saving changes when launching pureref without enabling `skip
    opening last workfile`

    """
    work_dir = get_workdir()
    for name in [PUREREF_METADATA_CREATE_CONTEXT,
                 PUREREF_SECTION_NAME_INSTANCES,
                 PUREREF_SECTION_NAME_CONTAINERS]:
        # PureRef would launch untitled.pur file from
        # temp directory when there is no last workfile.
        json_dir = os.path.join(
            work_dir, ".pureref_metadata", "untitled", name).replace(
                "\\", "/"
            )
        if not os.path.exists(json_dir):
            continue
        all_fname_list = [jfile for jfile in os.listdir(json_dir)
                          if jfile.endswith("json")]
        for fname in all_fname_list:
            os.remove(f"{json_dir}/{fname}")


def show_tools_dialog() -> None:
    """Show dialog with tools.

    Dialog will stay visible.
    """
    from ayon_pureref.api import tools_ui

    tools_ui.show_tools_dialog()
