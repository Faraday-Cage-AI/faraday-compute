"""Evidence needed before moving an approved workload to another provider."""

import re

# Match the AWS error class, never a substring of user-controlled training logs.
REJECTIONS = {"InsufficientInstanceCapacity", "ResourceLimitExceeded", "InsufficientCapacity"}
_REASON = re.compile(
    r"^(?:CapacityError|InsufficientInstanceCapacity|InsufficientCapacity|ResourceLimitExceeded)"
    r"(?::|$)",
    re.IGNORECASE,
)


def rejected(exc):
    """Only a response to CreateTrainingJob can establish a synchronous refusal."""
    return (
        exc.operation_name == "CreateTrainingJob"
        and exc.response.get("Error", {}).get("Code") in REJECTIONS
    )


def refused(row):
    """Call only after verifying ownership, immutable job settings and termination.

    SageMaker can accept a job, then report a capacity failure while still
    pending. The meter can be absent in that case. Absence alone proves nothing.
    """
    if (
        row.get("TrainingJobStatus") != "Failed"
        or row.get("SecondaryStatus") != "Failed"
        or not _REASON.match(row.get("FailureReason") or "")
        or row.get("TrainingStartTime") is not None
        or row.get("ModelArtifacts")
        or row.get("WarmPoolStatus")
        or row.get("ResourceConfig", {}).get("SelectedInstanceType")
        or row.get("ResourceConfig", {}).get("SelectedInstanceCount")
    ):
        return False
    for field in ("BillableTimeInSeconds", "TrainingTimeInSeconds"):
        if field in row and (type(row[field]) is not int or row[field] != 0):
            return False
    transitions = row.get("SecondaryStatusTransitions")
    if not isinstance(transitions, list) or len(transitions) < 2:
        return False
    states = [x.get("Status") if isinstance(x, dict) else None for x in transitions]
    return states[-1] == "Failed" and all(s in ("Starting", "Pending") for s in states[:-1])
