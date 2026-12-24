"""KRR strategy "tiered": one percentile per run, measured over three look-backs.

Run as: python tiered.py tiered --history_duration 2160 --own_hours 360 --memory_percentile 99 ...
The request KRR reports is the percentile over `own_hours`. The same percentile over 15 days, `own_hours` and 90 days is in
the `info` field as JSON, so that rightsizer.py can compare them. No limit is recommended.
"""
import json

import pydantic as pd
import robusta_krr
from robusta_krr.api.models import K8sObjectData, MetricsPodData, ResourceRecommendation, ResourceType, RunResult
from robusta_krr.api.strategies import BaseStrategy, StrategySettings
from robusta_krr.core.integrations.prometheus.metrics import PercentileCPULoader, PrometheusMetric

RECENT, LONG = 360, 2160  # hours

# What the kernel cannot reclaim: working set minus active file cache.
MEM = """(max(container_memory_working_set_bytes{{{s}}}) by (container, pod, job)
          - max(container_memory_total_active_file_bytes{{{s}}}) by (container, pod, job))[{d}:{st}]"""


def _mem(o, duration, step):
    pods = "|".join(p.name for p in o.pods)
    return MEM.format(s=f'namespace="{o.namespace}",pod=~"{pods}",container="{o.container}"', d=duration, st=step)


def cpu_loader(percentile, hours):
    class Loader(PercentileCPULoader(percentile)):
        def get_query(self, object, duration, step):
            return super().get_query(object, f"{hours}h", step)

    Loader.__name__ = f"cpu{hours}"
    return Loader


def memory_loader(percentile, hours):
    class Loader(PrometheusMetric):
        def get_query(self, object, duration, step):
            return f"quantile_over_time({percentile / 100}, {_mem(object, f'{hours}h', step)})"

    Loader.__name__ = f"memory{hours}"
    return Loader


class SamplesLoader(PrometheusMetric):
    def get_query(self, object, duration, step):
        return f"count_over_time({_mem(object, f'{LONG}h', step)})"


class TieredStrategySettings(StrategySettings):
    own_hours: int = pd.Field(LONG, gt=0, description="The tier's look-back, in hours.")
    cpu_percentile: float = pd.Field(90, gt=0, le=100, description="CPU request percentile.")
    memory_percentile: float = pd.Field(90, gt=0, le=100, description="Memory request percentile.")
    memory_buffer_percentage: float = pd.Field(10, ge=0, description="Buffer on the memory request.")
    min_pod_hours: float = pd.Field(24, ge=0, description="Ignore pods with less history, unless all have less.")


class TieredStrategy(BaseStrategy[TieredStrategySettings]):
    """Percentile requests over three look-backs."""

    display_name = "tiered"

    @property
    def description(self):  # without this KRR raises NotImplementedError after the whole scan
        return f"tiered: {self.settings}"

    @property
    def windows(self):
        return sorted({RECENT, self.settings.own_hours, LONG})

    @property
    def metrics(self):
        s = self.settings
        return [
            SamplesLoader,
            *(cpu_loader(s.cpu_percentile, h) for h in self.windows),
            *(memory_loader(s.memory_percentile, h) for h in self.windows),
        ]

    def run(self, history: MetricsPodData, object_data: K8sObjectData) -> RunResult:
        s = self.settings
        hours = {pod: v[0, 1] * s.timeframe_duration / 60 for pod, v in history["SamplesLoader"].items()}
        keep = {pod for pod, h in hours.items() if h >= s.min_pod_hours} or set(hours)

        def recommend(resource, factor):
            values = {}
            for h in self.windows:
                found = [v[:, 1].max() for pod, v in history[f"{resource}{h}"].items() if pod in keep]
                if found:
                    values[h] = float(max(found)) * factor
            if s.own_hours not in values:
                return ResourceRecommendation.undefined(info="No data")
            return ResourceRecommendation(request=values[s.own_hours], limit=None, info=json.dumps(values))

        return {
            ResourceType.CPU: recommend("cpu", 1),
            ResourceType.Memory: recommend("memory", 1 + s.memory_buffer_percentage / 100),
        }


if __name__ == "__main__":
    robusta_krr.run()
