from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from reel2notes.config import AppConfig, QualityLoopConfig
from reel2notes.models.verify import VerifyDocument, VerifyIssue, VerifyStatus

NodeName = Literal["write", "verify", "publish"]


@dataclass
class QualityLoopState:
    """Mutable state passed through the write <-> verify -> publish state graph."""

    sha256: str
    loop_count: int = 0
    max_rewrite_loops: int = 1
    min_grounding_score: float = 0.8
    reroute_on_high_severity: bool = True
    flagged_issues: list[VerifyIssue] = field(default_factory=list)
    grounding_score: float | None = None
    status: VerifyStatus | None = None
    history: list[NodeName] = field(default_factory=list)
    next_node: NodeName = "write"


def has_high_severity(issues: list[VerifyIssue]) -> bool:
    """Return True if any issue has high severity."""
    return any(issue.severity == "high" for issue in issues)


def should_rewrite(state: QualityLoopState, verify_doc: VerifyDocument) -> bool:
    """Decide whether verify should route back to write instead of publish."""
    if state.loop_count >= state.max_rewrite_loops:
        return False
    if state.reroute_on_high_severity and has_high_severity(verify_doc.issues):
        return True
    if verify_doc.grounding_score < state.min_grounding_score:
        return True
    return False


def build_rewrite_feedback(issues: list[VerifyIssue]) -> str:
    """Format flagged verifier issues into a concise prompt block for rewrite."""
    if not issues:
        return ""
    lines = ["Fix the following issues flagged by the verifier:"]
    for issue in issues:
        lines.append(f"- [{issue.severity}] ({issue.type}): {issue.sentence}")
    return "\n".join(lines)


class QualityLoopGraph:
    """State-graph runner for the write <-> verify -> publish quality loop."""

    def __init__(self, cfg: QualityLoopConfig | None = None) -> None:
        self.cfg = cfg or QualityLoopConfig()

    @classmethod
    def from_config(cls, app_cfg: AppConfig) -> QualityLoopGraph:
        """Construct a QualityLoopGraph from AppConfig."""
        return cls(app_cfg.quality_loop)

    def initial_state(self, sha256: str) -> QualityLoopState:
        """Create initial graph state for a video."""
        return QualityLoopState(
            sha256=sha256,
            max_rewrite_loops=self.cfg.max_rewrite_loops,
            min_grounding_score=self.cfg.min_grounding_score,
            reroute_on_high_severity=self.cfg.reroute_on_high_severity,
        )

    def run(
        self,
        sha256: str,
        *,
        write_fn: Callable[[QualityLoopState], None],
        verify_fn: Callable[[QualityLoopState], VerifyDocument],
        publish_fn: Callable[[QualityLoopState], None] | None = None,
    ) -> QualityLoopState:
        """Execute write <-> verify until passing or max_rewrite_loops, then publish."""
        state = self.initial_state(sha256)

        while True:
            node = state.next_node
            state.history.append(node)

            if node == "write":
                write_fn(state)
                state.next_node = "verify"
            elif node == "verify":
                verify_doc = verify_fn(state)
                state.grounding_score = verify_doc.grounding_score
                state.status = verify_doc.status
                state.flagged_issues = list(verify_doc.issues)

                if should_rewrite(state, verify_doc):
                    state.loop_count += 1
                    state.next_node = "write"
                else:
                    state.next_node = "publish"
            elif node == "publish":
                if publish_fn is not None:
                    publish_fn(state)
                return state
            else:
                raise ValueError(f"unknown state-graph node: {node!r}")
