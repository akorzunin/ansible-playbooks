"""Offline checks for monitoring's inventory/provisioning contract."""

import copy
import ipaddress
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
import tomllib

import jinja2
import yaml
from ansible.plugins.filter.core import to_bool


STACK = Path(__file__).resolve().parents[1]
ROOT = STACK.parents[1]


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        inventory = yaml.safe_load((ROOT / "hosts.example.yml").read_text())
        children = inventory["all"]["children"]
        self.groups = {
            name: list(group.get("hosts", {})) for name, group in children.items()
        }
        defaults = children["monitored_nodes"]["vars"]
        self.hostvars = {
            name: {
                **defaults,
                "ansible_host": f"{name}.example.test",
                **(settings or {}),
            }
            for name, settings in children["monitored_nodes"]["hosts"].items()
        }
        self.environment = jinja2.Environment(
            undefined=jinja2.StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.environment.filters["to_json"] = json.dumps
        self.environment.filters["bool"] = to_bool
        self.environment.globals.update(
            monitoring_smtp_user="monitoring@example.test",
            monitoring_smtp_password="fixture-app-password",
        )

    def prometheus(self, **settings):
        template = self.environment.from_string(
            (STACK / "prometheus.yml.j2").read_text()
        )
        rendered = template.render(groups=self.groups, hostvars=self.hostvars, **settings)
        return yaml.safe_load(rendered)

    def targets(self, job):
        jobs = {
            entry["job_name"]: entry for entry in self.prometheus()["scrape_configs"]
        }
        return {
            entry["labels"]["node"]: entry
            for entry in jobs[job]["static_configs"]
        }

    def test_environment_is_rendered_from_shared_credentials_without_local_env(self):
        play = yaml.safe_load((STACK / "deploy.yml").read_text())[0]
        self.assertNotIn("monitoring_env_file", play["vars"])
        task = next(task for task in play["tasks"] if task.get("register") == "monitoring_environment")
        self.assertEqual(task["ansible.builtin.template"]["src"], "grafana.env.j2")
        self.assertEqual(task["ansible.builtin.template"]["mode"], "0600")
        self.assertTrue(task["no_log"])
        validate = next(task for task in play["tasks"] if task["name"] == "Validate Grafana administrator credentials")
        self.assertNotIn("when", validate)
        rendered = self.environment.from_string((STACK / "grafana.env.j2").read_text()).render(
            monitoring_grafana_admin_user="fixture-user", monitoring_grafana_admin_password="fixture-secret")
        self.assertIn('GF_SECURITY_ADMIN_USER="fixture-user"', rendered)
        self.assertIn('GF_SECURITY_ADMIN_PASSWORD="fixture-secret"', rendered)
        self.assertIn("GF_PATHS_PROVISIONING=/etc/grafana/provisioning", rendered)
        self.assertIn("GF_USERS_ALLOW_SIGN_UP=false", rendered)
        self.assertIn("NO_PROXY=localhost,127.0.0.1,prometheus,loki", rendered)

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose is needed to check dotenv quoting")
    def test_environment_quotes_credentials_without_compose_interpolation(self):
        template = self.environment.from_string((STACK / "grafana.env.j2").read_text())
        # Offline `config` only: never starts containers or talks to a Docker daemon.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            compose = root / "compose.yml"
            compose.write_text("services:\n  fixture:\n    image: scratch\n    env_file: .env\n")
            for secret in ("p$a$$s${UNSET}", "quotes'\"\\\\", "пароль", "line\nnext"):
                with self.subTest(secret=secret):
                    (root / ".env").write_text(template.render(
                        monitoring_grafana_admin_user="fixture-user", monitoring_grafana_admin_password=secret,
                        monitoring_smtp_password=secret))
                    result = subprocess.run(
                        ["docker", "compose", "--env-file", "/dev/null", "-f", str(compose), "config", "--format", "json"],
                        capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    value = json.loads(result.stdout)["services"]["fixture"]["environment"]["GF_SECURITY_ADMIN_PASSWORD"]
                    # Compose config escapes literal dollars again for round-trip serialization.
                    self.assertEqual(value.replace("$$", "$"), secret)
                    smtp = json.loads(result.stdout)["services"]["fixture"]["environment"]["GF_SMTP_PASSWORD"]
                    self.assertEqual(smtp.replace("$$", "$"), secret)
                    self.assertNotIn("not set", result.stderr)

    def test_active_nodes_ports_and_alert_opt_in(self):
        targets = self.targets("telegraf")
        self.assertEqual(set(targets), {"workstation", "pi", "nk1", "dyn1"})
        self.assertEqual(targets["workstation"]["targets"], ["telegraf:9273"])
        self.assertEqual(targets["pi"]["targets"], ["192.168.1.58:9273"])
        self.assertEqual(targets["nk1"]["targets"], ["nk1.example.test:9273"])
        self.assertEqual(targets["dyn1"]["targets"], ["dyn1.example.test:9273"])
        opted_in = {node for node, target in targets.items() if target["labels"]["availability_alert"] == "true"}
        self.assertEqual(opted_in, {"nk1", "dyn1"})
        jobs = {job["job_name"] for job in self.prometheus()["scrape_configs"]}
        self.assertEqual(jobs, {"prometheus", "grafana", "telegraf", "nvidia-gpu-exporter"})

    def test_vpn_monitor_scrape_is_opt_in_and_credentials_are_not_inline(self):
        for enabled in (False, "false"):
            jobs = self.prometheus(monitoring_vpn_monitor_enabled=enabled)["scrape_configs"]
            self.assertNotIn("vpn-monitor", {job["job_name"] for job in jobs})
        jobs = self.prometheus(monitoring_vpn_monitor_enabled=True)["scrape_configs"]
        job = next(job for job in jobs if job["job_name"] == "vpn-monitor")
        self.assertEqual(job["static_configs"][0]["targets"], ["vpn-monitor:8081"])
        self.assertEqual(job["authorization"], {
            "credentials_file": "/etc/prometheus/secrets/vpn-monitor-token"})
        compose = yaml.safe_load((STACK / "compose.yml").read_text())
        self.assertIn("./secrets:/etc/prometheus/secrets:ro", compose["services"]["prometheus"]["volumes"])
        dashboard = json.loads((STACK / "grafana/dashboards/vpn-monitor.json").read_text())
        self.assertEqual(dashboard["uid"], "vpn-monitor")
        self.assertTrue(all("vpn_monitor_" in target["expr"]
                            for panel in dashboard["panels"] for target in panel["targets"]))

    def test_retired_nodes_are_excluded_even_if_added_to_monitored_group(self):
        for host in ("nt1", "GE1"):
            self.assertIn(host, self.groups["retired_nodes"])
            self.assertNotIn(host, self.groups["monitored_nodes"])
        for host in self.groups["retired_nodes"]:
            self.groups["monitored_nodes"].append(host)
            self.hostvars[host] = copy.deepcopy(self.hostvars["nk1"])
        self.assertEqual(set(self.targets("telegraf")), {"workstation", "pi", "nk1", "dyn1"})

    def test_disabled_nodes_are_not_scraped(self):
        for disabled in (False, "false"):
            with self.subTest(disabled=disabled):
                self.hostvars["nk1"]["monitoring_enabled"] = disabled
                self.assertNotIn("nk1", self.targets("telegraf"))

    def test_string_false_does_not_enable_availability_alerts(self):
        self.hostvars["nk1"]["monitoring_availability_alert"] = "false"
        self.assertEqual(self.targets("telegraf")["nk1"]["labels"]["availability_alert"], "false")

    def test_new_node_and_address_override_need_no_new_jobs(self):
        self.groups["monitored_nodes"].append("newnode")
        self.hostvars["newnode"] = {
            "ansible_host": "ssh.example.test",
            "monitoring_address": "10.10.10.10",
            "monitoring_node": "stable-name",
            "monitoring_client_telegraf_port": 9991,
        }
        self.assertEqual(self.targets("telegraf")["stable-name"]["targets"], ["10.10.10.10:9991"])
        self.assertEqual(len(self.prometheus()["scrape_configs"]), 4)

    def test_no_empty_jobs_when_all_nodes_are_disabled(self):
        for host in self.groups["monitored_nodes"]:
            self.hostvars[host]["monitoring_enabled"] = False
        self.assertEqual([job["job_name"] for job in self.prometheus()["scrape_configs"]], ["prometheus", "grafana"])

    def test_telegraf_availability_opt_in_is_preserved(self):
        self.hostvars["remote_workstation"]["monitoring_availability_alert"] = True
        target = self.targets("telegraf")["workstation"]
        self.assertEqual(target["labels"]["availability_alert"], "true")

    def test_exporters_are_retired_only_after_coverage_and_ownership_checks(self):
        tasks = yaml.safe_load((STACK / "deploy.yml").read_text())[0]["tasks"]
        names = [task["name"] for task in tasks]
        verify = names.index("Wait for Telegraf host and container metrics in Prometheus")
        ownership = names.index("Refuse to remove exporters belonging to another Compose project")
        retire = names.index("Retire legacy workstation exporters after Telegraf verification")
        self.assertLess(verify, ownership)
        self.assertLess(ownership, retire)
        self.assertIn("length == 13", tasks[verify]["until"])
        self.assertEqual(tasks[retire]["community.docker.docker_container"]["state"], "absent")
        self.assertIn("not ansible_check_mode", tasks[retire]["when"])
        compose = next(task["community.docker.docker_compose_v2"] for task in tasks if "community.docker.docker_compose_v2" in task)
        self.assertFalse(compose.get("remove_orphans", False))

    def test_telegraf_collects_host_and_docker_metrics_without_host_ports(self):
        compose = yaml.safe_load((STACK / "compose.yml").read_text())
        service = compose["services"]["telegraf"]
        self.assertEqual(service["image"], "telegraf:1.40.2-alpine")
        self.assertNotIn("ports", service)
        self.assertNotIn("privileged", service)
        self.assertEqual(service["user"], "root")
        self.assertEqual(service["entrypoint"], ["telegraf"])
        self.assertIn("/:/hostfs:ro,rslave", service["volumes"])
        self.assertIn("/var/run/docker.sock:/var/run/docker.sock:ro", service["volumes"])
        self.assertEqual(service["environment"]["HOST_PROC"], "/hostproc")
        self.assertIn("/proc:/hostproc:ro", service["volumes"])
        self.assertIn("/proc/1/net:/hostproc/net:ro", service["volumes"])
        self.assertEqual(service["environment"]["HOST_MOUNT_PREFIX"], "/hostfs")
        template = self.environment.from_string((ROOT / "roles/monitoring_client/templates/telegraf.conf.j2").read_text())
        config = tomllib.loads(template.render(**self.hostvars["remote_workstation"], inventory_hostname="remote_workstation"))
        self.assertEqual(config["agent"]["hostname"], "workstation")
        self.assertEqual(config["agent"]["interval"], "15s")
        self.assertEqual(set(config["inputs"]), {"cpu", "mem", "system", "disk", "diskio", "net", "docker"})
        output, = config["outputs"]["prometheus_client"]
        self.assertEqual(output["listen"], ":9273")
        self.assertFalse(output["string_as_label"])
        docker, = config["inputs"]["docker"]
        self.assertEqual(docker["container_state_include"], ["running"])
        self.assertEqual(docker["docker_label_include"], [
            "com.docker.compose.project", "com.docker.compose.service",
        ])
        self.assertNotIn("nodeexporter", compose["services"])
        self.assertNotIn("cadvisor", compose["services"])
        self.assertNotIn("depends_on", compose["services"]["prometheus"])
        play = yaml.safe_load((STACK / "deploy.yml").read_text())[0]
        template_task = next(task for task in play["tasks"] if task["name"] == "Render workstation Telegraf configuration")
        self.assertTrue(template_task["ansible.builtin.template"]["src"].endswith("roles/monitoring_client/templates/telegraf.conf.j2"))
        reload = next(task for task in play["tasks"] if task["name"] == "Reload services when managed configuration changes")
        self.assertIn("telegraf", reload["community.docker.docker_compose_v2"]["services"])

    def test_remote_agents_have_stable_hostnames_and_source_restrictions(self):
        template = self.environment.from_string((ROOT / "roles/monitoring_client/templates/telegraf.conf.j2").read_text())
        for host in ("remote_pi", "nk1", "dyn1"):
            variables = self.hostvars[host]
            config = tomllib.loads(template.render(**variables, inventory_hostname=host))
            self.assertEqual(config["agent"]["hostname"], variables.get("monitoring_node", host))
            self.assertEqual(config["outputs"]["prometheus_client"][0]["ip_range"], variables["monitoring_telegraf_allowed_sources"])
            self.assertNotIn("0.0.0.0/0", variables["monitoring_telegraf_allowed_sources"])
        self.assertEqual(self.hostvars["remote_pi"]["monitoring_client_telegraf_image"], "telegraf:1.40.2")
        self.assertEqual(self.hostvars["remote_pi"]["monitoring_client_telegraf_bind_address"], "192.168.1.58")

    def test_example_vps_allowlists_restrict_public_access_to_scraper(self):
        for host in ("nk1", "dyn1"):
            sources = self.hostvars[host]["monitoring_telegraf_allowed_sources"]
            self.assertIn("198.51.100.5/32", sources)
            networks = [ipaddress.ip_network(source) for source in sources]
            self.assertTrue(any(ipaddress.ip_address("198.51.100.5") in network for network in networks))
            for address in ("198.51.100.6", "203.0.113.5"):
                self.assertFalse(any(ipaddress.ip_address(address) in network for network in networks))

    def test_client_retirement_requires_per_node_metrics_and_backup(self):
        play = yaml.safe_load((STACK / "retire-exporters.yml").read_text())[0]
        self.assertEqual(play["hosts"], "monitored_nodes:!monitoring_servers:!retired_nodes")
        self.assertEqual(play["serial"], 1)
        verify = play["tasks"][0]
        self.assertIn("delegate_to", verify)
        self.assertIn('node="{{ monitoring_node', verify["vars"]["monitoring_telegraf_query"])
        self.assertIn("length == 13", verify["until"])
        names = [task["name"] for task in play["tasks"]]
        self.assertLess(names.index("Back up legacy exporter Compose files without changing their projects"), names.index("Remove legacy exporters after verified Telegraf cutover and backup"))
        remove = play["tasks"][-1]["community.docker.docker_container"]
        self.assertEqual(remove["state"], "absent")
        self.assertNotIn("force_kill", remove)

    def test_gpu_target_has_stable_workstation_label(self):
        self.assertEqual(self.targets("nvidia-gpu-exporter"), {
            "workstation": {
                "targets": ["nvidia-gpu-exporter:9835"],
                "labels": {"node": "workstation"},
            },
        })

    def test_no_empty_gpu_job_when_gpu_node_is_disabled(self):
        self.hostvars["remote_workstation"]["monitoring_enabled"] = False
        jobs = [job["job_name"] for job in self.prometheus()["scrape_configs"]]
        self.assertNotIn("nvidia-gpu-exporter", jobs)

    def test_dashboards_use_stable_datasource_and_node_selector(self):
        dashboards = list((STACK / "grafana/dashboards").glob("*.json"))
        self.assertEqual(len(dashboards), 3)
        uids = set()
        for path in dashboards:
            dashboard = json.loads(path.read_text())
            uids.add(dashboard["uid"])
            self.assertFalse(dashboard["editable"])
            self.assertNotIn("__NODE_NAME__", path.read_text())
            selector = "server" if dashboard["uid"] == "vpn-monitor" else "node"
            self.assertEqual(dashboard["templating"]["list"][0]["name"], selector)
            for panel in dashboard["panels"]:
                self.assertEqual(panel["datasource"]["uid"], "monitoring-prometheus")
                for query in panel["targets"]:
                    if panel["title"] == "Workstation → Telegram":
                        self.assertIn('node="workstation"', query["expr"])
                    else:
                        self.assertIn(f'{selector}=~"${selector}"', query["expr"])
                    self.assertNotIn("nodeexporter-", query["expr"])
                    self.assertNotIn("cadvisor-", query["expr"])
        self.assertEqual(uids, {"monitoring-nodes", "monitoring-nvidia", "vpn-monitor"})
        self.assertFalse((STACK / "grafana/dashboards/telegraf.json").exists())

    def test_nvidia_dashboard_matches_exporter_metrics_and_units(self):
        dashboard = json.loads((STACK / "grafana/dashboards/nvidia.json").read_text())
        self.assertEqual(dashboard["title"], "NVIDIA GPUs")
        self.assertEqual(dashboard["graphTooltip"], 1)
        variable, = dashboard["templating"]["list"]
        self.assertEqual(variable["query"]["query"], 'label_values(up{job="nvidia-gpu-exporter"}, node)')
        self.assertEqual(variable["definition"], variable["query"]["query"])
        self.assertTrue(variable["multi"])
        self.assertTrue(variable["includeAll"])
        expected = {
            "GPU exporter availability": (["up"], None),
            "GPU utilization": (["nvidia_smi_utilization_gpu_ratio"], "percentunit"),
            "VRAM usage": (["nvidia_smi_memory_used_bytes", "nvidia_smi_memory_total_bytes"], "bytes"),
            "GPU temperature": (["nvidia_smi_temperature_gpu"], "celsius"),
            "GPU power": (["nvidia_smi_power_draw_watts", "nvidia_smi_power_limit_watts"], "watt"),
            "GPU fan speed": (["nvidia_smi_fan_speed_ratio"], "percentunit"),
            "GPU clocks": (["nvidia_smi_clocks_current_graphics_clock_hz", "nvidia_smi_clocks_current_memory_clock_hz"], "hertz"),
        }
        self.assertEqual({panel["title"] for panel in dashboard["panels"]}, set(expected))
        for panel in dashboard["panels"]:
            metrics, unit = expected[panel["title"]]
            self.assertEqual([target["expr"] for target in panel["targets"]], [
                f'{metric}{{job="nvidia-gpu-exporter", node=~"$node"}}' for metric in metrics
            ])
            if unit is None:
                self.assertTrue(panel["targets"][0]["instant"])
                self.assertFalse(panel["targets"][0]["range"])
            else:
                self.assertEqual(panel["fieldConfig"]["defaults"]["unit"], unit)
                for target in panel["targets"]:
                    self.assertIn("{{node}}", target["legendFormat"])
                    self.assertIn("{{uuid}}", target["legendFormat"])
            if unit == "percentunit":
                self.assertEqual(panel["fieldConfig"]["defaults"]["max"], 1)

    def test_combined_dashboard_contains_node_and_container_metrics(self):
        dashboard = json.loads((STACK / "grafana/dashboards/nodes.json").read_text())
        self.assertEqual(dashboard["title"], "Nodes & Containers")
        self.assertEqual(dashboard["graphTooltip"], 1)
        variables = dashboard["templating"]["list"]
        self.assertEqual([variable["name"] for variable in variables], ["node", "container"])
        self.assertEqual(
            variables[0]["query"]["query"],
            'query_result(count by (node) (up{job=~"nodeexporter|cadvisor|telegraf"}))',
        )
        self.assertEqual(variables[0]["definition"], variables[0]["query"]["query"])
        self.assertTrue(variables[0]["multi"])
        self.assertTrue(variables[0]["includeAll"])
        self.assertEqual(variables[0]["regex"], '/node="([^"]+)"/')
        # Expand All to discovered nodes, not .* matching retired nodes' history.
        self.assertFalse(variables[0].get("allValue"))
        panels = {panel["title"]: panel for panel in dashboard["panels"]}
        self.assertNotIn("Host collector availability", panels)
        self.assertNotIn("Container collector availability", panels)
        availability = panels["Collector availability"]
        self.assertEqual(availability["targets"][0]["expr"],
                         'max by (node) (up{job=~"nodeexporter|telegraf", node=~"$node"})')
        self.assertTrue(availability["targets"][0]["instant"])
        self.assertFalse(availability["targets"][0]["range"])
        self.assertEqual(availability["gridPos"], {"h": 5, "w": 12, "x": 0, "y": 0})
        self.assertEqual(panels["CPU count"]["gridPos"], {"h": 5, "w": 8, "x": 16, "y": 0})
        self.assertIn("CPU utilization", panels)
        self.assertIn("Memory utilization", panels)
        self.assertIn("Filesystem utilization", panels)
        self.assertIn('(disk_total{job="telegraf", node=~"$node"} > 0)', panels["Filesystem utilization"]["targets"][0]["expr"])
        self.assertIn("Network traffic", panels)
        self.assertEqual(len(dashboard["panels"]), 13)
        self.assertNotIn("Disk usage (used bytes)", panels)
        disk = panels["Available disk space"]
        self.assertEqual(disk["fieldConfig"]["defaults"]["unit"], "bytes")
        self.assertIn('disk_free{job="telegraf"', disk["targets"][0]["expr"])
        self.assertIn('node_filesystem_avail_bytes{job="nodeexporter"', disk["targets"][0]["expr"])
        self.assertIn('or on (node, mountpoint)', disk["targets"][0]["expr"])
        cpu = panels["CPU count"]["targets"][0]
        self.assertIn('system_n_cpus{job="telegraf"', cpu["expr"])
        self.assertIn('count by (node) (node_cpu_seconds_total', cpu["expr"])
        self.assertTrue(cpu["instant"])
        self.assertFalse(cpu["range"])
        for period, target in zip((1, 5, 15), panels["Load average (1 / 5 / 15 minutes)"]["targets"]):
            self.assertIn(f'system_load{period}', target["expr"])
            self.assertIn(f'node_load{period}', target["expr"])
            self.assertIn('or on (node)', target["expr"])
        containers = [panel for panel in dashboard["panels"] if panel["title"].startswith("Container ") and panel["type"] == "timeseries"]
        self.assertEqual(len(containers), 4)
        for panel in containers:
            self.assertEqual(panel["gridPos"]["w"], 24)
            legend = panel["options"]["legend"]
            self.assertEqual(legend["placement"], "right")
            self.assertEqual(legend["displayMode"], "table")
            self.assertTrue(legend["showLegend"])
            self.assertEqual(legend["calcs"], ["lastNotNull"])
            self.assertEqual(legend["sortBy"], "Last *")
            self.assertTrue(legend["sortDesc"])
            expr = panel["targets"][0]["expr"]
            self.assertIn('sum by (node, name)', expr)
            self.assertIn('or on (node, name)', expr)
            self.assertIn('job="telegraf"', expr)
            self.assertIn('job="cadvisor"', expr)
            self.assertEqual(panel["targets"][0]["legendFormat"], "{{node}} / {{name}}")

    def test_container_memory_does_not_subtract_cache_twice(self):
        dashboard = json.loads((STACK / "grafana/dashboards/nodes.json").read_text())
        panel = next(panel for panel in dashboard["panels"] if panel["id"] == 11)
        expr = panel["targets"][0]["expr"]
        self.assertIn(
            'label_replace(docker_container_mem_usage{job="telegraf", node=~"$node", container_name=~"$container"},',
            expr,
        )
        self.assertNotIn("inactive_file", expr)
        self.assertNotIn("clamp_min", expr)
        self.assertIn('or on (node, name)', expr)
        self.assertIn('container_memory_working_set_bytes{job="cadvisor"', expr)
        self.assertIn("already cache-adjusted", panel["description"])
        self.assertEqual(panel["fieldConfig"]["defaults"]["unit"], "bytes")

    def test_container_filter_covers_both_collectors_and_only_container_charts(self):
        dashboard = json.loads((STACK / "grafana/dashboards/nodes.json").read_text())
        variable = dashboard["templating"]["list"][1]
        self.assertEqual(variable["label"], "Container")
        self.assertEqual(variable["type"], "query")
        self.assertTrue(variable["multi"])
        self.assertTrue(variable["includeAll"])
        self.assertEqual(variable["allValue"], ".*")
        self.assertEqual(variable["current"]["value"], "$__all")
        self.assertEqual(variable["refresh"], 1)
        self.assertEqual(variable["sort"], 1)
        query = variable["query"]["query"]
        self.assertEqual(variable["definition"], query)
        self.assertTrue(query.startswith("query_result("))
        self.assertIn('label_replace(docker_container_mem_usage', query)
        self.assertIn('"name", "$1", "container_name", "(.+)"', query)
        self.assertIn('container_memory_working_set_bytes', query)
        self.assertEqual(query.count('node=~"$node"'), 2)
        self.assertNotIn("$container", query)
        pattern = variable["regex"].strip("/")
        for name in ("arr-sonarr-1", "my.container", "grafana"):
            self.assertEqual(re.search(pattern, f'{{name="{name}"}} 1').group(1), name)
        for panel in dashboard["panels"]:
            for target in panel["targets"]:
                expr = target["expr"]
                if panel["type"] != "timeseries" or not panel["title"].startswith("Container "):
                    self.assertNotIn("$container", expr)
                    continue
                for selector in re.findall(r"\{([^{}]+)\}", expr):
                    with self.subTest(panel=panel["title"], selector=selector):
                        label = "container_name" if 'job="telegraf"' in selector else "name"
                        self.assertIn(f'{label}=~"$container"', selector)

    def test_dashboard_panels_have_unique_ids_and_do_not_overlap(self):
        for path in (STACK / "grafana/dashboards").glob("*.json"):
            with self.subTest(dashboard=path.name):
                panels = json.loads(path.read_text())["panels"]
                self.assertEqual(len({panel["id"] for panel in panels}), len(panels))
                for index, panel in enumerate(panels):
                    pos = panel["gridPos"]
                    self.assertGreater(pos["w"], 0)
                    self.assertGreater(pos["h"], 0)
                    self.assertGreaterEqual(pos["x"], 0)
                    self.assertGreaterEqual(pos["y"], 0)
                    self.assertLessEqual(pos["x"] + pos["w"], 24)
                    for other in panels[index + 1:]:
                        other_pos = other["gridPos"]
                        self.assertTrue(
                            pos["x"] + pos["w"] <= other_pos["x"]
                            or other_pos["x"] + other_pos["w"] <= pos["x"]
                            or pos["y"] + pos["h"] <= other_pos["y"]
                            or other_pos["y"] + other_pos["h"] <= pos["y"],
                            f'{panel["title"]} overlaps {other["title"]}',
                        )

    def test_alert_is_multidimensional_and_independent_of_dashboard_variables(self):
        rules = yaml.safe_load(
            (STACK / "grafana/provisioning/alerting/rules.yml").read_text()
        )
        group = next(group for group in rules["groups"] if group["name"] == "Node availability")
        rule = group["rules"][0]
        query, condition = rule["data"]
        self.assertEqual(rule["for"], "2m")
        self.assertEqual(rule["noDataState"], "NoData")
        self.assertEqual(rule["execErrState"], "Error")
        self.assertEqual(query["datasourceUid"], "monitoring-prometheus")
        self.assertEqual(query["model"]["expr"], 'up{job=~"nodeexporter|telegraf", availability_alert="true"}')
        self.assertTrue(query["model"]["instant"])
        self.assertEqual(condition["model"]["type"], "threshold")
        self.assertEqual(condition["model"]["conditions"][0]["evaluator"], {"type": "lt", "params": [1]})

    def test_disk_alert_covers_writable_filesystems_on_all_nodes(self):
        rules = yaml.safe_load(
            (STACK / "grafana/provisioning/alerting/rules.yml").read_text()
        )
        group = next(group for group in rules["groups"] if group["name"] == "Disk space")
        rule = group["rules"][0]
        query, condition = rule["data"]
        self.assertEqual(group["interval"], "1m")
        self.assertEqual(rule["uid"], "monitoring-disk-space-low")
        self.assertEqual(rule["for"], "5m")
        self.assertEqual(rule["condition"], condition["refId"])
        self.assertEqual(rule["noDataState"], "NoData")
        self.assertEqual(rule["execErrState"], "Error")
        self.assertEqual(query["datasourceUid"], "monitoring-prometheus")
        expr = query["model"]["expr"]
        self.assertIn('100 * disk_free{job="telegraf", mode="rw"', expr)
        self.assertIn('disk_total{job="telegraf", mode="rw"', expr)
        self.assertIn('"mountpoint", "$1", "path"', expr)
        self.assertIn('or on (node, mountpoint)', expr)
        self.assertIn('100 * node_filesystem_avail_bytes{job="nodeexporter"', expr)
        self.assertIn('/ node_filesystem_size_bytes{job="nodeexporter"', expr)
        self.assertIn('fstype!~"tmpfs|overlay|squashfs"', expr)
        self.assertIn('(node_filesystem_readonly{job="nodeexporter"} == 0)', expr)
        self.assertIn('(node_filesystem_size_bytes{job="nodeexporter"} > 0)', expr)
        self.assertNotIn("availability_alert", expr)
        self.assertNotIn("$node", expr)
        self.assertTrue(query["model"]["instant"])
        self.assertFalse(query["model"]["range"])
        self.assertEqual(condition["model"]["type"], "threshold")
        self.assertEqual(
            condition["model"]["conditions"][0]["evaluator"],
            {"type": "lt", "params": [20]},
        )
        self.assertIn("$labels.node", rule["annotations"]["summary"])
        self.assertIn("$labels.mountpoint", rule["annotations"]["summary"])

    def test_telegram_template_preserves_numeric_ids_and_literal_dollars(self):
        template = self.environment.from_string(
            (STACK / "grafana/provisioning/alerting/contact-points.yml.j2").read_text()
        )
        rendered = yaml.safe_load(template.render(
            monitoring_telegram_bot_token="123:dummy$literal",
            monitoring_telegram_chat_id=-100123456,
        ))
        contact = rendered["contactPoints"][0]
        receiver = contact["receivers"][0]
        self.assertEqual(receiver["type"], "telegram")
        self.assertEqual(receiver["settings"]["bottoken"], "123:dummy$$literal")
        self.assertEqual(receiver["settings"]["chatid"], "-100123456")
        policies = yaml.safe_load(
            (STACK / "grafana/provisioning/alerting/policies.yml").read_text()
        )
        self.assertEqual(policies["policies"][0]["receiver"], contact["name"])
        self.assertIn("node", policies["policies"][0]["group_by"])

    @unittest.skipUnless(shutil.which("promtool"), "promtool is needed to evaluate failure counters")
    def test_delivery_failure_query_handles_absent_and_first_failure_counters(self):
        groups = yaml.safe_load((STACK / "grafana/provisioning/alerting/rules.yml").read_text())["groups"]
        group = next(group for group in groups if group["name"] == "Notification delivery")
        expr = group["rules"][0]["data"][0]["model"]["expr"]
        metric = 'grafana_alerting_notification_requests_failed_total{job="grafana",org="1",integration="%s"}'
        cases = [
            ("no attempts yet", None, "", "2m", 0),
            ("zero failures", "telegram", "0+0x30", "10m", 0),
            ("first failure is one sample", "telegram", "_ _ 1+0x30", "2m", 1),
            ("first failure remains visible", "telegram", "_ _ 1+0x30", "10m", 1),
            ("old failure expires", "telegram", "1+0x30", "20m", 0),
            ("later failure", "telegram", "1+0x19 2+0x10", "21m", 1),
            ("counter reset", "telegram", "1+0x19 0 1+0x10", "22m", 1),
            ("email failures do not loop", "email", "_ _ 1+0x30", "2m", 0),
        ]
        tests = []
        for name, integration, values, time, expected in cases:
            tests.append({
                "name": name, "interval": "1m",
                "input_series": ([{"series": metric % integration, "values": values}] if integration else []),
                "promql_expr_test": [{
                    "expr": f"({expr}) > bool 0", "eval_time": time,
                    "exp_samples": [{"labels": "{}", "value": expected}],
                }],
            })
        probe = next(rule for rule in group["rules"] if rule["uid"] == "monitoring-telegram-proxy")
        tests.append({
            "name": "hourly probe holds the latest result, recovers and expires",
            "interval": "1m",
            "input_series": [{
                "series": 'workstation_telegram_result_code{job="telegraf",node="workstation"}',
                "values": "0 stale " + "_ " * 58 + "3 stale " + "_ " * 58 + "0 stale",
            }],
            "promql_expr_test": [{
                "expr": probe["data"][0]["model"]["expr"], "eval_time": time,
                "exp_samples": [{"labels": "{}", "value": expected}],
            } for time, expected in [("59m", 1), ("61m", 0), ("119m", 0), ("121m", 1), ("186m", -1)]],
        })
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tests.yml"
            path.write_text(yaml.safe_dump({"evaluation_interval": "1m", "tests": tests}))
            result = subprocess.run(["promtool", "test", "rules", str(path)],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_gmail_uses_verified_starttls_and_shared_private_credentials(self):
        play = yaml.safe_load((STACK / "deploy.yml").read_text())[0]
        self.assertIn("GF_SMTP_USER", play["vars"]["monitoring_smtp_user"])
        self.assertIn("GF_SMTP_PASSWORD", play["vars"]["monitoring_smtp_password"])
        for variable, source, expected in (
            ("monitoring_smtp_user", "GF_SMTP_USER", "monitoring@example.test"),
            ("monitoring_smtp_password", "GF_SMTP_PASSWORD", "fixture-app-password"),
        ):
            template = self.environment.from_string(play["vars"][variable])
            self.assertEqual(template.render(**{source: f"  {expected}\n"}), expected)
            self.assertEqual(template.render(**{source: " \n "}), "")
        validate = next(task for task in play["tasks"] if task["name"] == "Validate Gmail fallback credentials")
        self.assertTrue(validate["no_log"])
        rendered = self.environment.from_string((STACK / "grafana.env.j2").read_text()).render(
            monitoring_grafana_admin_user="fixture-user", monitoring_grafana_admin_password="fixture-secret")
        for setting in (
            "GF_SMTP_ENABLED=true", "GF_SMTP_HOST=smtp.gmail.com:587",
            'GF_SMTP_USER="monitoring@example.test"',
            'GF_SMTP_PASSWORD="fixture-app-password"',
            'GF_SMTP_FROM_ADDRESS="monitoring@example.test"',
            "GF_SMTP_STARTTLS_POLICY=MandatoryStartTLS", "GF_SMTP_SKIP_VERIFY=false",
        ):
            self.assertIn(setting, rendered)

    def test_hourly_probe_uses_notification_proxy_only_on_workstation(self):
        play = yaml.safe_load((STACK / "deploy.yml").read_text())[0]
        template = self.environment.from_string((ROOT / "roles/monitoring_client/templates/telegraf.conf.j2").read_text())
        self.assertNotIn("http_response", tomllib.loads(template.render(inventory_hostname="remote_pi"))["inputs"])
        config = tomllib.loads(template.render(inventory_hostname="remote_workstation", **play["vars"]))
        self.assertFalse(config["agent"]["round_interval"])
        probe, = config["inputs"]["http_response"]
        self.assertEqual(probe["interval"], "1h")
        self.assertEqual(probe["http_proxy"], "http://host.docker.internal:20171")
        self.assertEqual(probe["urls"], ["https://api.telegram.org/"])
        self.assertFalse(probe["follow_redirects"])
        self.assertEqual(probe["response_status_code"], 302)
        self.assertEqual(probe["taginclude"], ["host"])
        self.assertEqual(probe["fieldinclude"], ["result_code"])
        service = yaml.safe_load((STACK / "compose.yml").read_text())["services"]["telegraf"]
        self.assertIn("host.docker.internal:host-gateway", service["extra_hosts"])

    def test_only_telegram_delivery_and_connectivity_warnings_route_to_email(self):
        template = self.environment.from_string(
            (STACK / "grafana/provisioning/alerting/contact-points.yml.j2").read_text())
        contacts = yaml.safe_load(template.render(
            monitoring_telegram_bot_token="fixture", monitoring_telegram_chat_id="42",
            monitoring_smtp_user="mail$literal@example.test"))["contactPoints"]
        email = next(contact for contact in contacts if contact["name"] == "Monitoring Email")
        receiver, = email["receivers"]
        self.assertEqual(receiver["type"], "email")
        self.assertEqual(receiver["settings"]["addresses"], "mail$$literal@example.test")
        self.assertTrue(receiver["disableResolveMessage"])
        policy, = yaml.safe_load((STACK / "grafana/provisioning/alerting/policies.yml").read_text())["policies"]
        self.assertEqual(policy["receiver"], "Monitoring Telegram")
        route, = policy["routes"]
        self.assertEqual(route["receiver"], email["name"])
        self.assertEqual(route["object_matchers"], [["notification_channel", "=", "email"]])
        self.assertFalse(route["continue"])
        groups = yaml.safe_load((STACK / "grafana/provisioning/alerting/rules.yml").read_text())["groups"]
        email_rules = [rule for group in groups for rule in group["rules"]
                      if rule["labels"].get("notification_channel") == "email"]
        rule, probe = email_rules
        self.assertEqual(probe["uid"], "monitoring-telegram-proxy")
        query, condition = probe["data"]
        self.assertEqual(condition["model"]["conditions"][0]["evaluator"], {"type": "lt", "params": [1]})
        dashboard = json.loads((STACK / "grafana/dashboards/nodes.json").read_text())
        panel = next(p for p in dashboard["panels"] if p["title"] == "Workstation → Telegram")
        self.assertEqual(panel["targets"][0]["expr"], query["model"]["expr"])
        self.assertIn('last_over_time(workstation_telegram_result_code{job="telegraf",node="workstation"}[65m])',
                      query["model"]["expr"])
        self.assertIn("or vector(-1)", query["model"]["expr"])
        self.assertEqual(rule["uid"], "monitoring-telegram-delivery-failed")
        self.assertEqual(rule["for"], "0s")
        self.assertIn('integration=~"telegram.*"', rule["data"][0]["model"]["expr"])
        self.assertIn("offset 15m", rule["data"][0]["model"]["expr"])
        jobs = {job["job_name"]: job for job in self.prometheus()["scrape_configs"]}
        self.assertEqual(jobs["grafana"]["static_configs"][0]["targets"], ["grafana:3000"])

    def test_provisioning_paths_and_datasource_uids_match(self):
        compose = yaml.safe_load((STACK / "compose.yml").read_text())
        volumes = compose["services"]["grafana"]["volumes"]
        self.assertIn("./grafana/provisioning:/etc/grafana/provisioning:ro", volumes)
        self.assertIn("./grafana/dashboards:/etc/grafana/dashboards:ro", volumes)
        providers = yaml.safe_load(
            (STACK / "grafana/provisioning/dashboards/monitoring.yml").read_text()
        )
        self.assertEqual(providers["providers"][0]["options"]["path"], "/etc/grafana/dashboards")
        self.assertFalse(providers["providers"][0]["disableDeletion"])
        sources = yaml.safe_load(
            (STACK / "grafana/provisioning/datasources/monitoring.yml").read_text()
        )
        self.assertEqual(
            {source["uid"] for source in sources["datasources"]},
            {"monitoring-prometheus", "monitoring-loki"},
        )

    def test_loki_uses_private_network_and_persistent_storage(self):
        compose = yaml.safe_load((STACK / "compose.yml").read_text())
        loki = compose["services"]["loki"]
        self.assertNotIn("ports", loki)
        self.assertIn("loki_data:/loki", loki["volumes"])
        self.assertIn("loki_data", compose["volumes"])
        vector = yaml.safe_load((STACK / "vector.yaml").read_text())
        self.assertEqual(vector["sinks"]["my_sink_id"]["endpoint"], "http://loki:3100")
        sources = yaml.safe_load((STACK / "grafana/provisioning/datasources/monitoring.yml").read_text())
        self.assertEqual(next(source["url"] for source in sources["datasources"]
                              if source["uid"] == "monitoring-loki"), "http://loki:3100")

    def test_wrapped_readiness_queries_preserve_all_metric_names(self):
        expected = {
            "cpu_usage_idle", "mem_available", "mem_total", "disk_free", "disk_total",
            "net_bytes_recv", "diskio_read_bytes", "system_load1", "system_n_cpus",
            "docker_container_cpu_usage_percent", "docker_container_mem_usage",
            "docker_container_net_rx_bytes", "docker_container_net_tx_bytes",
        }
        for filename in ("deploy.yml", "retire-exporters.yml"):
            tasks = yaml.safe_load((STACK / filename).read_text())[0]["tasks"]
            query = next(task["vars"]["monitoring_telegraf_query"] for task in tasks
                         if "monitoring_telegraf_query" in task.get("vars", {}))
            rendered = self.environment.from_string(query).render(monitoring_node="nk1", inventory_hostname="nk1")
            pattern = re.search(r'__name__=~"([^"]+)"', rendered).group(1)
            self.assertEqual(set(pattern.split("|")), expected)
            self.assertIn('node="nk1"', rendered)

    def test_native_client_has_host_metrics_without_docker(self):
        variables = {
            "inventory_hostname": "GE1",
            "monitoring_client_native": True,
            "monitoring_client_telegraf_bind_address": "0.0.0.0",
            "monitoring_client_telegraf_port": 9273,
            "monitoring_telegraf_allowed_sources": ["198.51.100.5/32"],
        }
        template = self.environment.from_string(
            (ROOT / "roles/monitoring_client/templates/telegraf.conf.j2").read_text()
        )
        config = tomllib.loads(template.render(**variables))
        self.assertEqual(config["agent"]["hostname"], "GE1")
        self.assertNotIn("docker", config["inputs"])
        self.assertIn("disk", config["inputs"])
        output, = config["outputs"]["prometheus_client"]
        self.assertEqual(output["listen"], "0.0.0.0:9273")
        self.assertEqual(output["ip_range"], ["198.51.100.5/32"])

    def test_native_install_validates_config_and_does_not_start_defaults(self):
        tasks = yaml.safe_load((ROOT / "roles/monitoring_client/tasks/native.yaml").read_text())
        install = next(task["ansible.builtin.apt"] for task in tasks if "ansible.builtin.apt" in task)
        self.assertEqual(install["policy_rc_d"], 101)
        template = next(task["ansible.builtin.template"] for task in tasks if "ansible.builtin.template" in task)
        self.assertIn("--test", template["validate"])
        download = next(task["ansible.builtin.get_url"] for task in tasks if "ansible.builtin.get_url" in task)
        self.assertTrue(download["checksum"].startswith("sha256:"))
        self.assertFalse(any("community.docker.docker_compose_v2" in task for task in tasks))

    def test_client_configuration_changes_notify_restart_handler(self):
        role = yaml.safe_load((ROOT / "roles/monitoring_client/tasks/compose.yaml").read_text())
        template = next(task for task in role if "ansible.builtin.template" in task)
        handlers = yaml.safe_load((ROOT / "roles/monitoring_client/handlers/main.yaml").read_text())
        handler = next(handler for handler in handlers if handler["name"] == template["notify"])
        restart = handler["community.docker.docker_compose_v2"]
        self.assertEqual(restart["state"], "restarted")
        self.assertEqual(restart["services"], ["telegraf"])
        self.assertFalse(restart["dependencies"])

    def test_client_deploy_excludes_server_and_retired_nodes(self):
        client = yaml.safe_load((STACK / "deploy-clients.yml").read_text())[0]
        self.assertEqual(client["hosts"], "monitored_nodes:!monitoring_servers:!retired_nodes")
        role = yaml.safe_load((ROOT / "roles/monitoring_client/tasks/compose.yaml").read_text())
        self.assertEqual(client["serial"], 1)
        deploy = next(task["community.docker.docker_compose_v2"] for task in role if "community.docker.docker_compose_v2" in task)
        self.assertEqual(deploy["project_src"], "/srv/monitoring/telegraf")
        self.assertFalse(deploy.get("remove_orphans", False))
        self.assertFalse(any("ansible.builtin.import_role" in task for task in role))

    def test_configuration_reload_does_not_force_recreation(self):
        play = yaml.safe_load((STACK / "deploy.yml").read_text())[0]
        compose_tasks = [
            task for task in play["tasks"]
            if "community.docker.docker_compose_v2" in task
        ]
        self.assertEqual(compose_tasks[0]["community.docker.docker_compose_v2"]["recreate"], "auto")
        reload = compose_tasks[1]
        self.assertEqual(reload["community.docker.docker_compose_v2"]["state"], "restarted")
        self.assertIn("loki", reload["community.docker.docker_compose_v2"]["services"])
        self.assertIn("when", reload)

    def test_cleanup_is_opt_in_and_follows_backup(self):
        play = yaml.safe_load((STACK / "deploy.yml").read_text())[0]
        self.assertFalse(play["vars"]["monitoring_replace_ui"])
        includes = [task for task in play["tasks"] if "ansible.builtin.include_tasks" in task]
        self.assertEqual([task["ansible.builtin.include_tasks"] for task in includes], ["backup.yml", "replace-ui.yml"])
        self.assertIn("monitoring_replace_ui | bool", includes[1]["when"])
        self.assertIn("not ansible_check_mode", includes[1]["when"])
        cleanup = yaml.safe_load((STACK / "replace-ui.yml").read_text())
        self.assertIn("monitoring_archive_result.rc == 0", cleanup[0]["ansible.builtin.assert"]["that"])
        dashboard_tasks = [
            task for task in cleanup[-1]["block"]
            if task["name"] in ("Inspect legacy dashboards before deleting anything", "Delete legacy dashboards")
        ]
        self.assertEqual(len(dashboard_tasks), 2)
        for task in dashboard_tasks:
            for path in (STACK / "grafana/dashboards").glob("*.json"):
                self.assertIn(json.loads(path.read_text())["uid"], task["when"])


if __name__ == "__main__":
    unittest.main()
