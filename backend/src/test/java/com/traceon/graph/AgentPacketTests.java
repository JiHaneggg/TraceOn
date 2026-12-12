package com.traceon.graph;

import static com.traceon.common.Json.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import com.traceon.common.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.function.Supplier;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.io.TempDir;

/** Agent investigation packet link: docs/agent-packet-integration.md */
class AgentPacketTests {
    @TempDir Path dir;
    Path packetsDir;GraphService graphs;BoundedHttp http;ReviewService reviews;Map<String,Object> fixture;
    static final List<String> NO_DRAFT=List.of("revision_requested","rejected");

    @BeforeEach void setup() throws Exception {
        try(var input=getClass().getResourceAsStream("/judge-review.json")){fixture=parse(input.readAllBytes());}
        packetsDir=Files.createDirectories(dir.resolve("packets"));
        graphs=mock(GraphService.class);http=mock(BoundedHttp.class);
        when(graphs.current(anyString())).thenAnswer(i->copy(payload()));
        when(graphs.ifCurrent(anyString(),any())).thenAnswer(i->((Supplier<?>)i.getArgument(1)).get());
        when(http.call(any(),any(),isNull(),anyInt(),any())).thenAnswer(i->{
            String path=((URI)i.getArgument(0)).getPath();
            if(path.endsWith("/prepare"))return copy(prepared());
            if(path.endsWith("/verify"))return copy(child(prepared(),"verification"));
            if(path.contains("/citations/")){String id=URLDecoder.decode(path.substring(path.lastIndexOf('/')+1),StandardCharsets.UTF_8);return copy(child(child(fixture,"citations"),id));}
            throw new AssertionError(path);
        });
        reviews=new ReviewService(graphs,http,"http://127.0.0.1:8092");
    }
    Map<String,Object> payload(){return child(fixture,"payload");}
    Map<String,Object> prepared(){return child(fixture,"prepared");}
    Map<String,Object> packet(String createdAt,List<String> allowed) {
        var graph=child(payload(),"graph");
        return obj("schemaVersion","1.0","runId","RUN-test","createdAt",createdAt,
                "identity",obj("snapshotId","INV-not-a-spring-id","graphSha256",hash(graph),"ruleResultSha256",hash(child(payload(),"ruleResult")),
                        "targetTxId",graph.get("targetTxId"),"contextId",null,"corpusSha256",child(prepared(),"context").get("corpusSha256")),
                "outcome",obj("status","held","route","human_review","reasonCodes",List.of("no_suspicion_found")),
                "investigation",obj("checklist",List.of(),"unverifiedModelNotes",List.of(obj("step",1,"rationale","모델 메모"))),
                "investigationSection",obj("markdown","## 조사 결과\n\n의심 신호 없음"),
                "judge",obj("parts",obj("investigation",obj("decisionStatus","passed"),
                        "draft",obj("decisionStatus","held","verificationScore",50,"items",List.of(obj("reason","private model note"))))),
                "report",null,"priority",obj("checklistSuspiciousCount",0),
                "humanReviewRequired",true,"readyForSubmission",false,"allowedDecisions",allowed);
    }
    String write(Map<String,Object> body) throws Exception {return write(bytes(body));}
    String write(byte[] raw) throws Exception {String sha=sha(raw);Files.write(packetsDir.resolve(sha+".json"),raw);return sha;}
    HistoryStore store(){return new HistoryStore(dir.resolve("archive.sqlite3").toString());}
    HistoryService history(){return new HistoryService(graphs,reviews,store(),new AgentPackets(packetsDir.toString()));}
    String id(Map<String,Object> saved){return str(child(saved,"history"),"historyId");}
    Map<String,Object> decision(String value){return obj("decision",value,"note","검토 사유");}

    @Test void findsLatestPacketAndShowsBothVerdictsWithoutDraftDetails() throws Exception {
        write(packet("2026-12-01T00:00:00Z",NO_DRAFT));String newer=write(packet("2026-12-01T01:00:00Z",NO_DRAFT));
        var foreign=packet("2026-12-01T02:00:00Z",NO_DRAFT);child(foreign,"identity").put("graphSha256","0".repeat(64));write(foreign);
        Files.writeString(packetsDir.resolve("a".repeat(64)+".json"),"{}");
        var found=history().packetFor("snapshot-1",null);var view=child(found,"packet");
        assertEquals(2,found.get("candidates"));assertEquals(newer,view.get("packetSha256"));
        assertEquals("passed",child(view,"investigationJudge").get("decisionStatus"));
        assertEquals(obj("status","held","verificationScore",50),child(view,"agentDraftJudge"));
        assertFalse(view.containsKey("report"));assertFalse((Boolean)view.get("modelNotesVerified"));
        assertFalse((Boolean)child(view,"link").get("corpusChecked"));
    }
    @Test void noPacketFolderMeansNoPacketNotAnError() {
        var history=new HistoryService(graphs,reviews,store(),new AgentPackets(dir.resolve("missing").toString()));
        var found=history.packetFor("snapshot-1",null);assertNull(found.get("packet"));assertEquals(0,found.get("candidates"));
    }
    @Test void hashesTheOriginalBytesNotReserializedJson() throws Exception {
        String compact=text(packet("2026-12-01T00:00:00Z",NO_DRAFT));
        String raw=compact.replaceFirst("\\{\"allowedDecisions\"","{ \"tiny\": 1e-05, \"allowedDecisions\"")+"\n";
        String sha=write(raw.getBytes(StandardCharsets.UTF_8));var loaded=new AgentPackets(packetsDir.toString()).load(sha);
        assertEquals(raw,loaded.raw());assertNotEquals(sha,sha(bytes(loaded.body())));
    }
    @Test void rejectsMisnamedOversizedForeignShapeAndPathLikeIds() throws Exception {
        var packets=new AgentPackets(packetsDir.toString());
        String good=sha(bytes(packet("2026-12-01T00:00:00Z",NO_DRAFT)));
        Files.write(packetsDir.resolve(good+".json"),bytes(packet("2026-12-01T09:00:00Z",NO_DRAFT)));
        assertEquals("packet_integrity_failed",assertThrows(ApiException.class,()->packets.load(good)).code);
        var sealed=packet("2026-12-01T00:00:00Z",NO_DRAFT);sealed.put("packetSha256","f".repeat(64));String inner=write(sealed);
        assertEquals("packet_integrity_failed",assertThrows(ApiException.class,()->packets.load(inner)).code);
        byte[] big=new byte[AgentPackets.MAX_BYTES+1];Arrays.fill(big,(byte)' ');String large=write(big);
        assertEquals(413,assertThrows(ApiException.class,()->packets.load(large)).status);
        assertEquals(400,assertThrows(ApiException.class,()->packets.load("../../secret")).status);
        assertEquals(400,assertThrows(ApiException.class,()->packets.load("A".repeat(64))).status);
        assertEquals(404,assertThrows(ApiException.class,()->packets.load("b".repeat(64))).status);
    }
    @Test void decisionWithoutDraftFollowsAllowedDecisionsAndReopensWithoutThePacketFolder() throws Exception {
        String sha=write(packet("2026-12-01T00:00:00Z",NO_DRAFT));var history=history();
        assertEquals("approval_requires_verified_draft",assertThrows(ApiException.class,()->history.save("snapshot-1",null,decision("approved"),sha)).code);
        var resolved=decision("rejected");resolved.put("disposition","not_suspicious");
        var saved=history.save("snapshot-1",null,resolved,sha);
        Files.delete(packetsDir.resolve(sha+".json"));
        var cold=new HistoryService(mock(GraphService.class),mock(ReviewService.class),store());var opened=cold.open(id(saved));
        assertNull(opened.get("review"));assertEquals(sha,child(opened,"agentPacket").get("packetSha256"));
        assertEquals(sha,child(opened,"history").get("agentPacketSha256"));
        assertEquals("rejected",child(child(opened,"history"),"humanReview").get("decision"));
        assertEquals("not_suspicious",child(child(opened,"history"),"humanReview").get("disposition"));
        assertEquals("packet_allowed_decisions",child(child(opened,"agentPacket"),"link").get("decisionBasis"));
    }
    @Test void approvalWithoutSpringDraftIsRefusedEvenIfTheAgentVerifiedItsOwnDraft() throws Exception {
        var body=packet("2026-12-01T00:00:00Z",List.of("approved","revision_requested","rejected"));body.put("report",obj("reportId","RPT-agent-draft"));
        String sha=write(body);var history=history();
        assertEquals("approval_requires_verified_draft",assertThrows(ApiException.class,()->history.save("snapshot-1",null,decision("approved"),sha)).code);
        String onlyRejected=write(packet("2026-12-01T03:00:00Z",List.of("rejected")));
        assertEquals("decision_not_allowed",assertThrows(ApiException.class,()->history.save("snapshot-1",null,decision("revision_requested"),onlyRejected)).code);
        assertFalse(Files.exists(dir.resolve("archive.sqlite3")));
    }
    @Test void decisionWithoutDraftOrPacketIsStillRefused() {
        assertEquals("verified_draft_required",assertThrows(ApiException.class,()->history().save("snapshot-1",null,decision("rejected"),null)).code);
    }
    @Test void approvalWithSpringDraftAlsoRequiresPacketPermission() throws Exception {
        var body=packet("2026-12-01T00:00:00Z",NO_DRAFT);body.put("report",obj("reportId","RPT-agent-draft"));String sha=write(body);
        String reviewId=str(reviews.prepare("snapshot-1",0),"reviewId");var history=history();
        assertEquals("decision_not_allowed",assertThrows(ApiException.class,()->history.save("snapshot-1",reviewId,decision("approved"),sha)).code);
        assertEquals("packet_required_for_approval",assertThrows(ApiException.class,()->history.save("snapshot-1",reviewId,decision("approved"))).code);
        assertFalse(Files.exists(dir.resolve("archive.sqlite3")));
        history.save("snapshot-1",reviewId,decision("revision_requested"),sha);
    }

    @Test void olderPacketCannotApproveAfterAnInvestigationJudgeFailure() throws Exception {
        var body=packet("2026-12-01T00:00:00Z",List.of("approved","revision_requested","rejected"));
        body.put("hold",obj("node","report_judge","category","model_failure"));
        body.put("judge",null);
        String sha=write(body);
        String reviewId=str(reviews.prepare("snapshot-1",0),"reviewId");var history=history();
        assertEquals("decision_not_allowed",assertThrows(ApiException.class,()->history.save("snapshot-1",reviewId,decision("approved"),sha)).code);
        var view=child(history.packetFor("snapshot-1",reviewId),"packet");
        assertEquals(NO_DRAFT,view.get("allowedDecisions"));
        assertNull(view.get("agentDraftJudge"));
    }

    @Test void springVerifiedDraftAndPacketPermissionAllowApprovalAndRecordDifferentDrafts() throws Exception {
        var body=packet("2026-12-01T00:00:00Z",List.of("approved","revision_requested","rejected"));
        body.put("judge",obj("status","passed","parts",obj("draft",obj("status","passed"),"investigation",obj("status","passed"))));
        body.put("report",obj("reportId","RPT-agent-draft"));String sha=write(body);
        String reviewId=str(reviews.prepare("snapshot-1",0),"reviewId");var history=history();
        var saved=history.save("snapshot-1",reviewId,decision("approved"),sha);var link=child(child(history.open(id(saved)),"agentPacket"),"link");
        assertEquals(false,link.get("reportMatches"));assertEquals(true,link.get("corpusChecked"));assertEquals("spring_verified_draft",link.get("decisionBasis"));
    }
    @Test void refusesPacketFromAnotherCorpusOrAnotherQuery() throws Exception {
        var otherCorpus=packet("2026-12-01T00:00:00Z",NO_DRAFT);child(otherCorpus,"identity").put("corpusSha256","f".repeat(64));String corpus=write(otherCorpus);
        String reviewId=str(reviews.prepare("snapshot-1",0),"reviewId");var history=history();
        assertEquals("packet_corpus_mismatch",assertThrows(ApiException.class,()->history.save("snapshot-1",reviewId,decision("approved"),corpus)).code);
        var otherGraph=packet("2026-12-01T00:00:00Z",NO_DRAFT);child(otherGraph,"identity").put("graphSha256","0".repeat(64));String graph=write(otherGraph);
        assertEquals("packet_snapshot_mismatch",assertThrows(ApiException.class,()->history.save("snapshot-1",null,decision("rejected"),graph)).code);
        assertFalse(Files.exists(dir.resolve("archive.sqlite3")));
    }
    @Test void archiveRejectsAnEditedPacketText() throws Exception {
        String sha=write(packet("2026-12-01T00:00:00Z",NO_DRAFT));var history=history();var saved=history.save("snapshot-1",null,decision("rejected"),sha);
        var capture=copy(child(history.archive(id(saved)),"capture"));var stored=child(capture,"agentPacket");
        stored.put("raw",str(stored,"raw").replace("의심 신호 없음","의심 신호 있음"));
        var corrupt=new HistoryStore(dir.resolve("corrupt.sqlite3").toString());var bad=corrupt.put(capture);
        assertEquals(409,assertThrows(ApiException.class,()->corrupt.get(str(bad.body(),"historyId"))).status);
    }
    @Test void existingSavesWithoutPacketStillOpen() {
        String reviewId=str(reviews.prepare("snapshot-1",0),"reviewId");var history=history();var saved=history.save("snapshot-1",reviewId);
        var opened=history.open(id(saved));assertNull(opened.get("agentPacket"));assertFalse(child(opened,"history").containsKey("agentPacketSha256"));
    }
}
