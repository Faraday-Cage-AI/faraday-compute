import type { Student } from "./efficiency.ts";

export function studentPython(
    run: string,
    student: Student,
    row: Record<string, string | number>,
) {
    // Treat the operator-supplied values as JSON data, never Python expressions.
    const data = JSON.stringify({
        run_id: run,
        bits: student.bits,
        sha256: student.sha256,
        evidence_kind: "synthetic",
        row,
    });
    return `import asyncio
import json
import os

import httpx
from faraday_compute.efficiency.batching import StudentBatcher


async def main():
    pin = json.loads(${JSON.stringify(data)})
    example = pin.pop("row")
    headers = {"Authorization": "Bearer " + os.environ["FARADAY_API_TOKEN"]}
    async with httpx.AsyncClient(
        base_url=os.environ["FARADAY_URL"], headers=headers, trust_env=False
    ) as operator:
        async with StudentBatcher(operator, **pin) as model:
            print(await model.predict(example))


asyncio.run(main())`;
}
