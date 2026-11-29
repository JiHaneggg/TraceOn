package com.traceon.graph;

import static com.traceon.common.Json.*;
import java.time.LocalDateTime;
import java.util.*;

/** Evidence of the fixed four-deposit threshold in a managed seven-day slice. */
final class RepeatCashDeposit {
    static final String FORMAT = "Cash Deposit";
    static final String KEY = "repeatCashDeposit";
    static final int DAYS = 7;
    static final int PRIOR = 3;

    private RepeatCashDeposit() {}

    static boolean eligible(Map<String,Object> target) {
        return FORMAT.equals(target.get("paymentFormat"))
                && !target.get("fromAccountKey").equals(target.get("toAccountKey"));
    }

    static Map<String,Object> fromPrior(Map<String,Object> target, String since, List<Map<String,Object>> prior) {
        var asOf = time(target);
        var start = LocalDateTime.parse(since);
        if (!eligible(target) || !asOf.minusDays(DAYS).equals(start) || prior.size() > PRIOR)
            throw new IllegalArgumentException("Repeat deposit source scope");
        Set<String> ids = new HashSet<>();
        ids.add(str(target, "txId"));
        for (var edge : prior) {
            GraphService.validateEdge(edge);
            var stamp = time(edge);
            if (!ids.add(str(edge, "txId")) || stamp.isBefore(start) || !stamp.isBefore(asOf)
                    || !target.get("fromAccountKey").equals(edge.get("fromAccountKey"))
                    || !target.get("toAccountKey").equals(edge.get("toAccountKey"))
                    || !FORMAT.equals(edge.get("paymentFormat")))
                throw new IllegalArgumentException("Repeat deposit source evidence");
        }
        if (prior.size() != PRIOR) return null;
        var evidence = new ArrayList<>(prior.stream().sorted(GraphService.ORDER).map(e -> str(e, "txId")).toList());
        evidence.add(str(target, "txId"));
        return obj("policyId", "repeat-cash-deposit-v1", "windowDays", DAYS,
                "transactionCount", evidence.size(), "evidenceTxIds", evidence);
    }

    static Map<String,Object> checked(Map<String,Object> graph) {
        if (child(graph, "meta").get(KEY) == null) return null;
        var signal = child(child(graph, "meta"), KEY);
        var targetId = str(graph, "targetTxId");
        var edges = GraphService.index(rows(graph.get("edges")));
        var target = edges.get(targetId);
        if (target == null || !target.get("timestamp").equals(graph.get("asOf"))
                || !(signal.get("evidenceTxIds") instanceof List<?> ids) || ids.size() != PRIOR + 1
                || !targetId.equals(ids.getLast()) || !edges.keySet().containsAll(ids))
            throw new IllegalArgumentException("Repeat deposit evidence identity");
        var prior = ids.subList(0, PRIOR).stream().map(edges::get).toList();
        if (!signal.equals(fromPrior(target, str(graph, "windowStart"), prior)))
            throw new IllegalArgumentException("Repeat deposit evidence mismatch");
        return signal;
    }

    private static LocalDateTime time(Map<String,Object> edge) {
        return LocalDateTime.parse(str(edge, "timestamp"));
    }
}
