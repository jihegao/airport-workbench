export function stageGroups(flow) {
  return flow.phases.map((phase) => ({
    ...phase, steps: flow.nodes.filter((node) => node.phase === phase.id).sort((a, b) => a.row - b.row),
  }));
}

// Execution edges keep their operation endpoints. The diagram connects the rows
// that own them, with internal handoffs still available in the inspector.
export function operationOwners(flow) {
  const owners = new Map();
  for (const node of flow.nodes) {
    for (const op of node.operations ?? []) owners.set(op.id, node.id);
  }
  return owners;
}

export function stageEdges(flow) {
  const owners = operationOwners(flow);
  if (!owners.size) return flow.edges;
  return flow.edges.flatMap((edge) => {
    const source = owners.get(edge.source) ?? edge.source;
    const target = owners.get(edge.target) ?? edge.target;
    return source === target && edge.source !== edge.target ? [] : [{ ...edge, source, target }];
  });
}

export function nextStageId(flow, phase) {
  const ids = phase ? flow.phases.map((p) => p.id) :
    flow.nodes.flatMap((node) => [node.id, ...(node.operations ?? []).map((op) => op.id)]);
  const taken = new Set(ids);
  let i = ids.length + 1;
  let id;
  do {
    id = phase ? "P" + i : String(i).padStart(2, "0");
    i += 1;
  } while (taken.has(id));
  return id;
}

export function suggestedHandoff(groups, edges, phase, position) {
  const group = groups.findIndex((g) => g.id === phase);
  const row = groups.slice(0, group).reduce((n, g) => n + g.steps.length, 0) + position - 1;
  const steps = groups.flatMap((g) => g.steps);
  const prev = steps[row - 1]?.id;
  const next = steps[row]?.id;
  return edges.find((e) => e.source === prev && e.target === next && !e.when.length)
    ?? edges.find((e) => e.source === prev && e.port === "next" && !e.when.length)
    ?? edges.find((e) => e.target === next && !e.when.length)
    ?? edges.find((e) => e.source === prev && !e.when.length);
}
