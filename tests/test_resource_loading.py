import json
import subprocess
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError
from botocore.session import get_session
from botocore.stub import Stubber
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QComboBox, QDialog, QLineEdit, QMessageBox, QPushButton, QTreeWidget

from aws_connect.constants import DEFAULT_SETTINGS, emojis, strings
from aws_connect.qt import s3_explorer
from qt_test_helpers import AppHarness, FakeWorker, QtTestCase, WindowHarness


class AutomaticResourceLoadingTests(QtTestCase):
    def setUp(self):
        self.app = WindowHarness()
        self.addCleanup(self.app.close)
        self.app.settings = deepcopy(DEFAULT_SETTINGS)
        self.app.get_profile_region = Mock(return_value=("profile", "region"))
        self.app._current_profile_name = Mock(return_value="profile")
        self.app._initial_region = Mock(return_value="region")
        self.app._initializing = False
        self.app._threads = []
        self.app._loading_tabs = set()
        self.app._tab_keys = {}
        self.app._last_refresh_times = {}
        self.app._resource_cache = {}
        self.app._ecs_drill_cache = {}
        self.app._eks_drill_cache = {}
        self.app._resource_trees = {}
        self.app._resource_base_columns = {}
        self.app._resource_tag_columns = {}
        self.app._load_error_generation = 0
        self.app._load_error_context = None
        self.app._load_errors = {}
        self.app._load_errors_dialog = None
        self.app._load_errors_button = QPushButton(self.app)
        self.app._ensure_authenticated = Mock(return_value=True)
        self.app._restore_cached_resource = Mock(return_value=False)
        self.app._is_eks_effectively_enabled = Mock(return_value=True)
        self.app._is_s3_enabled = Mock(return_value=True)
        for name in (
            "load_regions",
            "load_profiles",
            "change_aws_session",
            "_refresh_status_message",
            "_clear_search_fields",
            "_mark_profile_known",
            "_clear_drill_levels",
            "_set_status_message",
            "_show_non_modal_message",
            "_sync_s3_columns",
            "_schedule_header_state_save",
            "_update_minimum_window_width",
            "_apply_idle_status",
            "_try_unlock_toolbar",
            "_ec2_check_poll_complete",
            "_rds_check_poll_complete",
            "on_ec2_search",
            "on_rds_search",
            "on_ecs_search",
            "on_eks_search",
            "_render_ecs_clusters",
            "_render_eks_clusters",
            "update_ec2_action_buttons",
            "update_rds_action_buttons",
            "update_ecs_action_buttons",
            "update_eks_action_buttons",
            "ecs_connect_button",
            "ecs_info_button",
            "eks_connect_button",
            "eks_info_button",
        ):
            setattr(self.app, name, Mock())
        self.error = ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "ListResources")
        self.app._fetch_ec2_items = Mock(side_effect=self.error)
        self.app._fetch_ecs_clusters_data = Mock(side_effect=self.error)
        self.app._fetch_eks_clusters_data = Mock(side_effect=self.error)
        self.app._create_aws_session = Mock()
        self.rds_pages = self.app._create_aws_session.return_value.client.return_value.get_paginator.return_value
        self.rds_pages.paginate.side_effect = self.error
        client = Mock()
        client.list_buckets_in_region.side_effect = self.error
        self.s3_client = client
        patcher = patch.object(s3_explorer, "S3Client", return_value=client)
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch.object(s3_explorer, "_cleanup_stale_drag_temp_dirs"):
            self.app.s3_widget = s3_explorer.S3ExplorerWidget(self.app, self.app)
        FakeWorker.instances = []
        patcher = patch("aws_connect.app.WorkerThread", FakeWorker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_account_load_consolidates_all_five_services_without_opening_dialogs(self):
        self.app._on_account_changed()
        self.assertEqual(len(FakeWorker.instances), 5)
        for worker in FakeWorker.instances:
            worker.complete()
        self.app._show_non_modal_message.assert_not_called()
        self.assertEqual(set(self.app._load_errors), {"ec2", "rds", "ecs", "eks", "s3"})
        self.assertFalse(self.app._load_errors_button.isHidden())
        self.assertIsNone(self.app._load_errors_dialog)
        self.assertEqual(self.app._loading_tabs, set())
        self.assertEqual(self.app._threads, [])
        for fetch in (
            self.app._fetch_ec2_items,
            self.app._fetch_ecs_clusters_data,
            self.app._fetch_eks_clusters_data,
            self.rds_pages.paginate,
            self.s3_client.list_buckets_in_region,
        ):
            fetch.side_effect = None
            fetch.return_value = []
        self.app._refresh_all_tabs()
        self.assertEqual(len(FakeWorker.instances), 10)
        remaining = {"ec2", "rds", "ecs", "eks", "s3"}
        for resource, worker in zip(("ec2", "rds", "ecs", "eks", "s3"), FakeWorker.instances[5:]):
            worker.complete()
            remaining.remove(resource)
            self.assertEqual(set(self.app._load_errors), remaining)
        self.assertTrue(self.app._load_errors_button.isHidden())
        self.app._show_non_modal_message.assert_not_called()

    def test_region_load_consolidates_errors_with_optional_services_disabled(self):
        self.app._is_eks_effectively_enabled.return_value = False
        self.app._is_s3_enabled.return_value = False
        self.app.region_combo = QComboBox(self.app)
        self.app.region_combo.addItem("other-region", "other-region")
        self.app.get_profile_region.return_value = ("profile", "other-region")
        self.app._on_region_changed()
        self.assertEqual(len(FakeWorker.instances), 3)
        for worker in FakeWorker.instances:
            worker.complete()
        self.app._show_non_modal_message.assert_not_called()
        self.assertEqual(set(self.app._load_errors), {"ec2", "rds", "ecs"})
        self.assertEqual(self.app.settings["aws"]["account_regions"]["profile"], "other-region")

    def test_stale_results_cannot_change_returned_account_errors_and_manual_reload_clears_one(self):
        self.app._on_account_changed()
        old_workers = list(FakeWorker.instances)
        self.app.get_profile_region.return_value = ("other", "other-region")
        self.app._current_profile_name.return_value = "other"
        self.app._initial_region.return_value = "other-region"
        self.app._on_account_changed()
        for worker in FakeWorker.instances[5:]:
            worker.complete()
        self.app.get_profile_region.return_value = ("profile", "region")
        self.app._current_profile_name.return_value = "profile"
        self.app._initial_region.return_value = "region"
        self.app._on_account_changed()
        for worker in FakeWorker.instances[10:]:
            worker.complete()
        current_errors = self.app._load_errors.copy()
        self.app._fetch_ec2_items.side_effect = RuntimeError("obsolete network failure")
        old_workers[0].complete()
        self.rds_pages.paginate.side_effect = None
        self.rds_pages.paginate.return_value = []
        self.app.on_rds_search = Mock()
        self.app._rds_check_poll_complete = Mock()
        for worker in old_workers[1:]:
            worker.complete()
        self.assertEqual(self.app._load_errors, current_errors)
        self.app._show_non_modal_message.assert_not_called()
        self.app._fetch_ec2_items.side_effect = None
        self.app._fetch_ec2_items.return_value = []
        self.app.ec2_refresh_view()
        FakeWorker.instances[-1].complete()
        self.assertEqual(set(self.app._load_errors), {"rds", "ecs", "eks", "s3"})
        self.app.ec2_refresh_view()
        self.app._fetch_ec2_items.side_effect = RuntimeError("manual failure")
        FakeWorker.instances[-1].complete()
        self.app._show_non_modal_message.assert_called_once()
        self.s3_client.list_buckets_in_region.side_effect = None
        self.s3_client.list_buckets_in_region.return_value = []
        self.app.s3_refresh_view()
        FakeWorker.instances[-1].complete()
        self.assertEqual(set(self.app._load_errors), {"rds", "ecs", "eks"})
        self.app._show_non_modal_message.assert_called_once()

    def test_initial_load_keeps_its_summary_context_through_credential_preflight(self):
        self.app._initializing = True
        self.app._ensure_authenticated.side_effect = [False, True]
        with patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()):
            self.app._initialize_after_show()
        self.addCleanup(self.app._credential_check_timer.stop)
        self.assertEqual(FakeWorker.instances, [])
        continuation = self.app._ensure_authenticated.call_args.kwargs["on_verified"]
        continuation()
        for worker in FakeWorker.instances:
            worker.complete()
        self.app._show_non_modal_message.assert_not_called()
        self.assertEqual(set(self.app._load_errors), {"ec2", "rds", "ecs", "eks", "s3"})


class ResourceLoadingTests(QtTestCase):
    @staticmethod
    def _mock_eks_kubeconfig(args, **kwargs):
        if "update-kubeconfig" in args:
            path = Path(args[args.index("--kubeconfig") + 1])
            path.write_text(args[args.index("--profile") + 1], encoding="utf-8")
        return Mock(returncode=0)

    def setUp(self):
        self.app = AppHarness()
        self.app.get_profile_region = Mock(return_value=("profile", "region"))
        self.app._set_tab_loading = Mock()
        self.app._start_worker = Mock()
        self.app.update_ec2_action_buttons = Mock()
        self.app.update_rds_action_buttons = Mock()

    def _load_two_region_profiles(self):
        self.app._start_worker.reset_mock()
        self.app._region_cache = {}
        self.app._current_profile_name = Mock(return_value="profile")
        self.app._initial_region = Mock(return_value="us-east-1")
        self.app._update_minimum_window_width = Mock()
        self.app._refresh_after_regions = True
        self.app._initializing = False
        self.app.refresh_views = Mock()
        self.app.region_combo = QComboBox()
        self.addCleanup(self.app.region_combo.deleteLater)
        self.old_regions = [("US East", [("us-east-1", "N. Virginia", "")])]
        self.new_regions = [("Europe", [("eu-west-1", "Ireland", ""), ("eu-west-2", "London", "")])]
        self.new_context = ("other", "eu-west-1", 2)
        self.app.load_regions(load_context=("profile", "us-east-1", 1))
        old_request = self.app._start_worker.call_args
        self.app._current_profile_name.return_value = "other"
        self.app._initial_region.return_value = "eu-west-1"
        self.app.load_regions(load_context=self.new_context)
        return old_request, self.app._start_worker.call_args

    def test_delayed_region_results_preserve_selected_profile_and_pending_refresh(self):
        for old_finishes_first in (True, False):
            with self.subTest(old_finishes_first=old_finishes_first):
                old_request, new_request = self._load_two_region_profiles()
                if not old_finishes_first:
                    new_request.args[1](self.new_regions)
                    self.app.region_combo.setCurrentIndex(self.app.region_combo.findData("eu-west-2"))
                selected_model = self.app.region_combo.model()
                selected_region = self.app.region_combo.currentData()
                pending_refresh = self.app._refresh_after_regions
                refresh_calls = self.app.refresh_views.call_args_list.copy()
                old_request.args[1](self.old_regions)
                self.assertIs(self.app.region_combo.model(), selected_model)
                self.assertEqual(self.app.region_combo.currentData(), selected_region)
                self.assertEqual(self.app._refresh_after_regions, pending_refresh)
                self.assertEqual(self.app.refresh_views.call_args_list, refresh_calls)
                self.assertEqual(self.app._region_cache["profile"], self.old_regions)
                if old_finishes_first:
                    new_request.args[1](self.new_regions)
                self.assertEqual(self.app._region_cache["other"], self.new_regions)
                self.app.refresh_views.assert_called_once_with(load_context=self.new_context)
                self.app._current_profile_name.return_value = "profile"
                self.app._initial_region.return_value = "us-east-1"
                self.app.load_regions()
                self.app._start_worker.assert_called()
                self.assertEqual(self.app._start_worker.call_count, 2)
                self.assertEqual(self.app.region_combo.currentData(), "us-east-1")

    def test_delayed_region_fallback_does_not_replace_selected_profile_or_consume_refresh(self):
        old_request, new_request = self._load_two_region_profiles()
        selected_model = self.app.region_combo.model()
        endpoints = {"partitions": [{"regions": {"us-east-1": {"description": "US East (N. Virginia)"}}}]}
        with patch("botocore.loaders.Loader") as loader:
            loader.return_value.load_data.return_value = endpoints
            old_request.kwargs["on_error"](RuntimeError("region lookup denied"))
        self.assertIs(self.app.region_combo.model(), selected_model)
        self.assertEqual(self.app.region_combo.currentData(), "eu-west-1")
        self.assertTrue(self.app._refresh_after_regions)
        self.app.refresh_views.assert_not_called()
        self.assertEqual(self.app._region_cache["profile"], self.old_regions)
        new_request.args[1](self.new_regions)
        self.app.refresh_views.assert_called_once_with(load_context=self.new_context)

    def test_ec2_fetch_reads_all_pages_and_retains_tags(self):
        client = Mock()
        client.get_paginator.return_value.paginate.return_value = [
            {
                "Reservations": [
                    {
                        "Instances": [
                            {
                                "InstanceId": "first",
                                "State": {"Name": "running"},
                                "InstanceType": "t3.micro",
                                "Tags": [{"Key": "Name", "Value": "name"}],
                                "RootDeviceType": "ebs",
                            }
                        ]
                    }
                ]
            },
            {
                "Reservations": [
                    {"Instances": [{"InstanceId": "second", "State": {"Name": "stopped"}, "InstanceType": "t3.small"}]}
                ]
            },
        ]
        with patch("aws_connect.aws.session.boto3.Session") as factory:
            factory.return_value.client.return_value = client
            rows = self.app._fetch_ec2_items("profile", "region")
        self.assertEqual([row["base"]["Instance ID"] for row in rows], ["first", "second"])
        self.assertEqual(rows[0]["base"]["Name"], "name")
        self.assertEqual(rows[0]["base"]["_root_device_type"], "ebs")
        self.assertEqual(rows[1]["base"]["Private IP"], "")
        client.get_paginator.assert_called_once_with("describe_instances")

    def test_rds_fetch_reads_all_pages_and_preserves_restrictions(self):
        client = Mock()
        client.get_paginator.return_value.paginate.return_value = [
            {
                "DBInstances": [
                    {
                        "DBInstanceIdentifier": "one",
                        "DBInstanceStatus": "available",
                        "Engine": "postgres",
                        "MultiAZ": True,
                        "ReadReplicaSourceDBInstanceIdentifier": "source",
                    }
                ]
            },
            {
                "DBInstances": [
                    {
                        "DBInstanceIdentifier": "two",
                        "DBInstanceStatus": "stopped",
                        "Engine": "aurora",
                        "DBClusterIdentifier": "cluster",
                    }
                ]
            },
        ]
        self.app.rds_refresh_view()
        fetch = self.app._start_worker.call_args.args[0]
        with patch("aws_connect.aws.session.boto3.Session") as factory:
            factory.return_value.client.return_value = client
            rows = fetch()
        self.assertEqual([row["base"]["DB identifier"] for row in rows], ["one", "two"])
        self.assertTrue(rows[0]["base"]["_multi_az"])
        self.assertEqual(rows[0]["base"]["_replica_source"], "source")
        self.assertEqual(rows[1]["base"]["_cluster_id"], "cluster")
        client.get_paginator.assert_called_once_with("describe_db_instances")

    def test_ecs_cluster_fetch_paginates_and_keeps_tags(self):
        client = Mock()
        client.get_paginator.return_value.paginate.return_value = [
            {"clusterArns": ["arn/one"]},
            {"clusterArns": ["arn/two"]},
        ]
        client.list_tags_for_resource.return_value = {"tags": [{"key": "team", "value": "test"}]}
        with patch("aws_connect.aws.session.boto3.Session") as factory:
            factory.return_value.client.return_value = client
            rows = self.app._fetch_ecs_clusters_data("profile", "region")
        self.assertEqual([row["base"]["ECS Resources"] for row in rows], ["one", "two"])
        self.assertEqual(rows[1]["tags"], {"team": "test"})

    def test_ecs_tasks_preserve_batch_limits_order_and_metadata(self):
        def describe_tasks(**kwargs):
            return {
                "tasks": [
                    {
                        "taskArn": arn,
                        "lastStatus": "RUNNING",
                        "enableExecuteCommand": True,
                        "containers": [{"name": "app"}],
                        "tags": [{"key": "team", "value": "test"}],
                    }
                    for arn in kwargs["tasks"]
                ]
            }

        for size in (0, 1, 99, 100, 101, 200, 201):
            with self.subTest(size=size):
                arns = [f"arn/task/{index}" for index in range(size)]
                client = Mock()
                client.get_paginator.return_value.paginate.return_value = [
                    {"taskArns": arns[:100]},
                    {"taskArns": arns[100:]},
                ]
                client.describe_tasks.side_effect = describe_tasks
                with patch("aws_connect.aws.session.boto3.Session") as factory:
                    factory.return_value.client.return_value = client
                    rows = self.app.populate_tasks("service", "cluster", "profile", "region")
                requests = [call.kwargs for call in client.describe_tasks.call_args_list]
                self.assertEqual([row["base"]["ARN"] for row in rows], arns)
                self.assertEqual(
                    [len(request["tasks"]) for request in requests],
                    [min(100, size - start) for start in range(0, size, 100)],
                )
                self.assertEqual([arn for request in requests for arn in request["tasks"]], arns)
                for request in requests:
                    self.assertEqual(request["cluster"], "cluster")
                    self.assertEqual(request["include"], ["TAGS"])
                    self.assertIsInstance(request["tasks"], list)
                for row in rows:
                    self.assertEqual(row["base"]["_task_status"], "RUNNING")
                    self.assertTrue(row["base"]["_exec_enabled"])
                    self.assertEqual(row["base"]["_containers"], [{"name": "app"}])
                    self.assertEqual(row["tags"], {"team": "test"})
                client.get_paginator.assert_called_once_with("list_tasks")
                client.get_paginator.return_value.paginate.assert_called_once_with(
                    cluster="cluster", serviceName="service"
                )

    def test_ecs_task_requests_match_installed_sdk_model(self):
        sdk = get_session()
        sdk.set_config_variable("profile", None)
        client = sdk.create_client(
            "ecs", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
        )
        close = getattr(client, "close", None)
        if close is not None:
            self.addCleanup(close)
        arns = [f"arn:aws:ecs:us-east-1:123456789012:task/cluster/{index:032x}" for index in range(101)]
        with Stubber(client) as stubber:
            stubber.add_response(
                "list_tasks",
                {"taskArns": arns[:100], "nextToken": "next"},
                {"cluster": "cluster", "serviceName": "service"},
            )
            stubber.add_response(
                "list_tasks",
                {"taskArns": arns[100:]},
                {"cluster": "cluster", "serviceName": "service", "nextToken": "next"},
            )
            for batch in (arns[:100], arns[100:]):
                stubber.add_response(
                    "describe_tasks",
                    {"tasks": [{"taskArn": arn} for arn in batch]},
                    {"cluster": "cluster", "tasks": batch, "include": ["TAGS"]},
                )
            with patch("aws_connect.aws.session.boto3.Session") as factory:
                factory.return_value.client.return_value = client
                rows = self.app.populate_tasks("service", "cluster", "profile", "us-east-1")
            self.assertEqual([row["base"]["ARN"] for row in rows], arns)
            stubber.assert_no_pending_responses()

    def test_ecs_task_batch_errors_are_not_swallowed(self):
        client = Mock()
        client.get_paginator.return_value.paginate.return_value = [
            {"taskArns": [f"arn/task/{index}" for index in range(201)]}
        ]
        error = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "DescribeTasks")
        client.describe_tasks.side_effect = [{"tasks": []}, error]
        with patch("aws_connect.aws.session.boto3.Session") as factory:
            factory.return_value.client.return_value = client
            with self.assertRaises(ClientError) as captured:
                self.app.populate_tasks("service", "cluster", "profile", "region")
        self.assertIs(captured.exception, error)
        self.assertEqual(client.describe_tasks.call_count, 2)

    def test_eks_namespace_json_parse_failure_warns_and_returns_empty(self):
        self.app._ensure_kubectl_path = Mock(return_value="kubectl")
        self.app._ensure_aws_cli_path = Mock(return_value="aws")
        self.app._subprocess_creationflags = Mock(return_value=0)
        with (
            patch("aws_connect.app.os.makedirs"),
            patch(
                "aws_connect.app.subprocess.run",
                side_effect=lambda args, **kwargs: (
                    self._mock_eks_kubeconfig(args, **kwargs)
                    if "update-kubeconfig" in args
                    else Mock(stdout="not valid JSON")
                ),
            ),
            self.assertLogs("aws-connect", level="WARNING") as warnings,
        ):
            rows = self.app.populate_eks_namespaces("cluster", "cluster-arn", "profile", "region")
        self.assertEqual(rows, [])
        self.assertTrue(any("kubectl" in message and "cluster" in message for message in warnings.output))

    def test_eks_deployment_json_parse_failure_warns_and_returns_empty(self):
        self.app._ensure_kubectl_path = Mock(return_value="kubectl")
        self.app._subprocess_creationflags = Mock(return_value=0)
        with (
            patch(
                "aws_connect.app.subprocess.run",
                return_value=Mock(
                    stdout="not valid JSON",
                ),
            ),
            self.assertLogs("aws-connect", level="WARNING") as warnings,
        ):
            rows = self.app.populate_eks_deployments("namespace", "cluster-arn", "kubeconfig")
        self.assertEqual(rows, [])
        self.assertTrue(any("kubectl" in message and "namespace" in message for message in warnings.output))

    def test_eks_namespace_valid_json_preserves_metadata(self):
        self.app._ensure_kubectl_path = Mock(return_value="kubectl")
        self.app._ensure_aws_cli_path = Mock(return_value="aws")
        self.app._subprocess_creationflags = Mock(return_value=0)
        payload = {"items": [{"metadata": {"name": "namespace"}, "status": {"phase": "Active"}}]}
        with (
            patch("aws_connect.app.os.makedirs"),
            patch(
                "aws_connect.app.subprocess.run",
                side_effect=lambda args, **kwargs: (
                    self._mock_eks_kubeconfig(args, **kwargs)
                    if "update-kubeconfig" in args
                    else Mock(stdout=json.dumps(payload))
                ),
            ),
        ):
            rows = self.app.populate_eks_namespaces("cluster", "cluster-arn", "profile", "region")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["base"]["EKS Resources"], "namespace")
        self.assertEqual(rows[0]["base"]["Status"], "Active")
        self.assertEqual(rows[0]["base"]["Context"], "cluster-arn")
        self.assertEqual(rows[0]["base"]["_cache_key"], "cluster-arn::ns::namespace")

    def test_eks_list_cli_errors_are_not_swallowed(self):
        self.app._ensure_kubectl_path = Mock(return_value="kubectl")
        self.app._ensure_aws_cli_path = Mock(return_value="aws")
        self.app._subprocess_creationflags = Mock(return_value=0)
        error = subprocess.CalledProcessError(1, ["kubectl", "get"], stderr="ExpiredToken")

        def fail_listing(args, **kwargs):
            if "update-kubeconfig" in args:
                return self._mock_eks_kubeconfig(args, **kwargs)
            raise error

        for method, arguments in (
            ("populate_eks_namespaces", ("cluster", "cluster-arn", "profile", "region")),
            ("populate_eks_deployments", ("namespace", "cluster-arn", "kubeconfig")),
        ):
            with (
                self.subTest(method=method),
                patch("aws_connect.app.os.makedirs"),
                patch(
                    "aws_connect.app.subprocess.run",
                    side_effect=fail_listing,
                ),
                self.assertRaises(subprocess.CalledProcessError) as raised,
            ):
                getattr(self.app, method)(*arguments)
            self.assertIs(raised.exception, error)

    def test_eks_kubeconfigs_are_isolated_when_profile_names_share_a_sanitized_form(self):
        self.app._ensure_kubectl_path = Mock(return_value="kubectl")
        self.app._ensure_aws_cli_path = Mock(return_value="aws")

        def run(args, **kwargs):
            if "update-kubeconfig" in args:
                return self._mock_eks_kubeconfig(args, **kwargs)
            return Mock(stdout='{"items": [{"metadata": {"name": "namespace"}}]}')

        with patch("aws_connect.app.subprocess.run", side_effect=run):
            first = self.app.populate_eks_namespaces("cluster", "cluster-arn", "a+b", "region")
            second = self.app.populate_eks_namespaces("cluster", "cluster-arn", "a_b", "region")
        first_path, second_path = (Path(rows[0]["base"]["Kubeconfig"]) for rows in (first, second))
        self.assertNotEqual(first_path, second_path)
        self.assertEqual(first_path.read_text(encoding="utf-8"), "a+b")
        self.assertEqual(second_path.read_text(encoding="utf-8"), "a_b")

    def test_refresh_error_clears_loading_flag(self):
        for resource in ("ec2", "rds"):
            getattr(self.app, f"{resource}_refresh_view")()
            callback = self.app._start_worker.call_args.kwargs["on_error"]
            callback(RuntimeError("failed"))
            self.app._set_tab_loading.assert_called_with(resource, False)

    def test_polling_stops_when_context_changes(self):
        self.app._ec2_poll_ids = {"one"}
        self.app._ec2_poll_ctx = ("other", "region")
        self.app._ec2_poll_timer = Mock()
        self.app.ec2_refresh_view = Mock()
        self.app._ec2_poll_tick()
        self.assertEqual(self.app._ec2_poll_ids, set())
        self.app._ec2_poll_timer.stop.assert_called_once()
        self.app.ec2_refresh_view.assert_not_called()

    def test_polling_ends_for_stable_or_removed_resources(self):
        self.app._rds_poll_ids = {"stable", "pending", "removed"}
        self.app._rds_poll_timer = Mock()
        self.app._rds_check_poll_complete(
            [
                {"base": {"DB identifier": "stable", "Status": "available"}},
                {"base": {"DB identifier": "pending", "Status": "starting"}},
            ]
        )
        self.assertEqual(self.app._rds_poll_ids, {"pending"})
        self.app._rds_check_poll_complete([])
        self.app._rds_poll_timer.stop.assert_called_once()


class EC2PickerTests(QtTestCase):
    def setUp(self):
        self.window = WindowHarness()
        self.addCleanup(self.cleanup_window)
        self.window.settings = deepcopy(DEFAULT_SETTINGS)
        self.window._resource_base_columns = {"ec2": ["Name", "Instance ID", "State", "Private IP"]}
        self.window.ec2_all_items = [
            {"base": {"Name": name, "Instance ID": f"i-{name}", "State": "stopped", "_root_device_type": "ebs"}}
            for name in ("first", "second")
        ]
        for name in ("save_settings", "_start_worker", "_set_tab_loading", "on_ec2_search", "_create_aws_session"):
            setattr(self.window, name, Mock())
        self.window.get_profile_region = Mock(return_value=("profile", "region"))

    def cleanup_window(self):
        self.window.close()
        self.window.deleteLater()
        self.qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def open_picker(self, inspect):
        def execute(dialog):
            dialog.show()
            self.qt_app.processEvents()
            try:
                inspect(dialog)
            finally:
                dialog.reject()
            return QDialog.DialogCode.Rejected

        with patch.object(QDialog, "exec", execute), patch.object(QMessageBox, "critical") as critical:
            self.window._open_ec2_picker_for_rds("profile", "region", "database.example", 5432)
        critical.assert_not_called()

    def controls(self, dialog):
        buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
        return (
            dialog.findChild(QTreeWidget),
            dialog.findChild(QLineEdit),
            buttons[f"{emojis.START} Start"],
            buttons[f"{emojis.REFRESH} {strings.REFRESH}"],
        )

    def test_picker_start_is_deferred_captures_target_and_blocks_reentrant_actions(self):
        def inspect(dialog):
            tree, search, start, refresh = self.controls(dialog)
            tree.setCurrentItem(tree.findItems("i-first", Qt.MatchFlag.MatchExactly, 1)[0])
            start.click()
            self.window._create_aws_session.assert_not_called()
            self.window._start_worker.assert_called_once()
            request = self.window._start_worker.call_args
            self.assertEqual(request.kwargs["context"], ("profile", "region"))
            self.assertTrue(request.kwargs.get("handle_auth", True))
            tree.setCurrentItem(tree.findItems("i-second", Qt.MatchFlag.MatchExactly, 1)[0])
            search.setText("second")
            self.assertFalse(start.isEnabled())
            self.assertFalse(refresh.isEnabled())
            start.click()
            refresh.click()
            self.window._start_worker.assert_called_once()
            request.args[0]()
            self.window._create_aws_session.assert_called_once_with("profile", "region")
            client = self.window._create_aws_session.return_value.client.return_value
            client.start_instances.assert_called_once_with(InstanceIds=["i-first"])
            request.args[1]({})
            self.assertEqual(self.window._start_worker.call_count, 2)
            fetched = self.window._start_worker.call_args
            self.assertEqual(fetched.kwargs["context"], ("profile", "region"))
            self.assertFalse(start.isEnabled())
            self.assertFalse(refresh.isEnabled())
            items = deepcopy(self.window.ec2_all_items)
            items[0]["base"]["State"] = "pending"
            fetched.args[1](items)
            self.assertTrue(refresh.isEnabled())
            search.clear()
            tree.setCurrentItem(tree.findItems("i-first", Qt.MatchFlag.MatchExactly, 1)[0])
            self.assertFalse(start.isEnabled())

        self.open_picker(inspect)

    def test_picker_start_and_refresh_failures_restore_controls(self):
        def inspect(dialog):
            tree, _search, start, refresh = self.controls(dialog)
            tree.setCurrentItem(tree.findItems("i-first", Qt.MatchFlag.MatchExactly, 1)[0])
            start.click()
            self.window._create_aws_session.assert_not_called()
            request = self.window._start_worker.call_args
            request.kwargs["on_error"](RuntimeError("login cancelled"))
            self.assertTrue(start.isEnabled())
            self.assertTrue(refresh.isEnabled())
            start.click()
            self.window._start_worker.call_args.args[1]({})
            fetched = self.window._start_worker.call_args
            fetched.kwargs["on_error"](RuntimeError("refresh failed"))
            self.assertTrue(start.isEnabled())
            self.assertTrue(refresh.isEnabled())

        self.open_picker(inspect)

    def test_picker_start_completion_after_close_does_not_refresh(self):
        def inspect(dialog):
            tree, _search, start, _refresh = self.controls(dialog)
            tree.setCurrentItem(tree.findItems("i-first", Qt.MatchFlag.MatchExactly, 1)[0])
            start.click()
            self.window._create_aws_session.assert_not_called()
            request = self.window._start_worker.call_args
            dialog.reject()
            request.args[1]({})
            self.window._start_worker.assert_called_once()

        self.open_picker(inspect)
