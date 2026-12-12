package com.traceon.graph;

import static com.traceon.common.Json.*;
import com.traceon.common.*;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.*;
import java.nio.file.*;
import java.time.OffsetDateTime;
import java.util.*;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/**
 * Read-only investigation packets written by agent-service (docs/agent-packet-integration.md).
 *
 * <p>File name = SHA-256 of the file bytes. The hash is always computed over the original bytes,
 * never over re-serialized JSON, because Python and Java format some numbers/control characters differently.
 * The archive keeps the original text so a reopened history can recompute the same hash.
 */
@Component
public class AgentPackets {
    static final int MAX_BYTES=1_000_000, MAX_FILES=500;
    static final List<String> DECISIONS=List.of("approved","revision_requested","rejected");
    private static final Logger log=LoggerFactory.getLogger(AgentPackets.class);
    private final Path dir;

    /** A packet whose name, bytes and shape were checked. {@code raw} is the exact UTF-8 file text. */
    public record Packet(String sha,String raw,Map<String,Object> body) {}
    public record Found(Packet packet,int candidates) {}

    public AgentPackets(@Value("${traceon.agent-packets:}") String dir) {
        this.dir=dir==null || dir.isBlank()?null:Path.of(dir).toAbsolutePath();
    }
    static AgentPackets disabled(){return new AgentPackets("");}

    public static boolean validId(String id){return id!=null && id.matches("[0-9a-f]{64}");}
    private static ApiException notFound(){return new ApiException(404,"packet_not_found","이 조회에 해당하는 조사 묶음을 찾지 못했습니다.");}
    private static ApiException corrupt(){return new ApiException(409,"packet_integrity_failed","조사 묶음의 파일 이름·내용·형식을 확인하지 못했습니다.");}

    /** Loads one packet by ID. Only {@code <dir>/<64 hex>.json} regular files are read. */
    public Packet load(String sha) {
        if(!validId(sha))throw new ApiException(400,"invalid_packet_id","조사 묶음 ID는 소문자 16진수 64자입니다.");
        if(dir==null)throw notFound();
        Path file=dir.resolve(sha+".json");
        try {
            if(!file.normalize().getParent().equals(dir.normalize()) || !Files.isRegularFile(file,LinkOption.NOFOLLOW_LINKS))throw notFound();
            if(Files.size(file)>MAX_BYTES)throw new ApiException(413,"packet_too_large","조사 묶음은 1MB까지 읽습니다.");
            return parse(sha,Files.readAllBytes(file));
        }catch(IOException ex){throw notFound();}
    }

    /** Verifies the byte hash, strict UTF-8 and the packet fields this backend relies on. */
    static Packet parse(String sha,byte[] bytes) {
        if(!validId(sha) || bytes.length==0 || bytes.length>MAX_BYTES || !Json.sha(bytes).equals(sha))throw corrupt();
        String raw;
        try{raw=StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();}
        catch(CharacterCodingException ex){throw corrupt();}
        Map<String,Object> body;
        try{body=Json.parse(bytes);}catch(RuntimeException ex){throw corrupt();}
        try {
            var identity=child(body,"identity");
            ok("1.0".equals(body.get("schemaVersion")) && !body.containsKey("packetSha256"));
            ok(str(identity,"graphSha256").matches("[0-9a-f]{64}") && str(identity,"ruleResultSha256").matches("[0-9a-f]{64}")
                    && str(identity,"targetTxId").matches("TX-\\d{9}"));
            ok(identity.get("corpusSha256")==null || identity.get("corpusSha256") instanceof String c && c.matches("[0-9a-f]{64}"));
            OffsetDateTime.parse(str(body,"createdAt"));
            ok(Boolean.TRUE.equals(body.get("humanReviewRequired")) && Boolean.FALSE.equals(body.get("readyForSubmission")));
            var allowed=body.get("allowedDecisions");
            ok(allowed instanceof List<?> list && !list.isEmpty() && new HashSet<>(list).size()==list.size() && DECISIONS.containsAll(list));
            ok(body.get("judge")==null || body.get("judge") instanceof Map);
        }catch(RuntimeException ex){throw corrupt();}
        return new Packet(sha,raw,body);
    }
    private static void ok(boolean condition){if(!condition)throw new IllegalArgumentException("Packet shape");}

    static boolean sameSnapshot(Packet packet,Map<String,Object> graph,Map<String,Object> ruleResult) {
        var identity=child(packet.body(),"identity");
        return hash(graph).equals(identity.get("graphSha256")) && hash(ruleResult).equals(identity.get("ruleResultSha256"))
                && Objects.equals(graph.get("targetTxId"),identity.get("targetTxId"));
    }

    /** Latest packet (createdAt, then ID) whose graph, rule result and target equal this snapshot. */
    public Found find(Map<String,Object> graph,Map<String,Object> ruleResult) {
        if(dir==null || !Files.isDirectory(dir))return new Found(null,0);
        List<Path> files=new ArrayList<>();
        try(var stream=Files.newDirectoryStream(dir,"*.json")){for(var file:stream){files.add(file);if(files.size()>MAX_FILES)break;}}
        catch(IOException ex){throw new ApiException(503,"packet_storage_unavailable","조사 묶음 폴더를 읽지 못했습니다.");}
        if(files.size()>MAX_FILES)throw new ApiException(503,"packet_storage_limit","조사 묶음 폴더의 파일이 너무 많습니다(최대 500개).");
        Packet best=null;int candidates=0;
        for(var file:files) {
            String name=file.getFileName().toString();String sha=name.substring(0,name.length()-5);
            if(!validId(sha)){log.warn("Ignoring agent packet with invalid file name: {}",name);continue;}
            Packet packet;
            try{packet=load(sha);}catch(ApiException ex){log.warn("Ignoring agent packet {}: {}",name,ex.code);continue;}
            if(!sameSnapshot(packet,graph,ruleResult))continue;
            candidates++;
            if(best==null || newer(packet,best))best=packet;
        }
        return new Found(best,candidates);
    }
    private static boolean newer(Packet a,Packet b) {
        int order=OffsetDateTime.parse(str(a.body(),"createdAt")).compareTo(OffsetDateTime.parse(str(b.body(),"createdAt")));
        return order>0 || order==0 && a.sha().compareTo(b.sha())>0;
    }

    /**
     * Links a packet to the saved snapshot and, if present, the Spring draft.
     * Preserves the archived link contract. New saves also enforce the packet's decision list.
     */
    static Map<String,Object> link(Packet packet,Map<String,Object> graph,Map<String,Object> ruleResult,
            Map<String,Object> review,String decision) {
        if(!sameSnapshot(packet,graph,ruleResult))
            throw new ApiException(409,"packet_snapshot_mismatch","조사 묶음이 현재 그래프·룰 결과와 다른 조회에서 만들어졌습니다.");
        var identity=child(packet.body(),"identity");
        boolean corpusChecked=false;Boolean reportMatches=null;
        if(review!=null) {
            Object corpus=identity.get("corpusSha256");
            if(corpus!=null) {
                if(!corpus.equals(child(review,"context").get("corpusSha256")))
                    throw new ApiException(409,"packet_corpus_mismatch","조사 묶음과 초안이 다른 문서 버전을 사용했습니다.");
                corpusChecked=true;
            }
            if(packet.body().get("report") instanceof Map<?,?> report && report.get("reportId")!=null)
                reportMatches=report.get("reportId").equals(child(review,"report").get("reportId"));
        }
        if(decision!=null && review==null) {
            // Approval always needs a draft that Spring itself verified; an agent-verified draft in the packet is not enough.
            if("approved".equals(decision))
                throw new ApiException(409,"approval_requires_verified_draft","승인은 Spring이 검증한 초안과 함께 저장해 주세요. 조사 묶음만으로는 수정 요청·반려만 저장할 수 있습니다.");
            if(!((List<?>)packet.body().get("allowedDecisions")).contains(decision))
                throw new ApiException(409,"decision_not_allowed","이 조사 묶음에서 허용하지 않은 결정입니다.");
        }
        return obj("snapshotMatched",true,"corpusChecked",corpusChecked,"reportMatches",reportMatches,
                "decisionBasis",review!=null?"spring_verified_draft":"packet_allowed_decisions");
    }

    static void requireAllowedDecision(Packet packet,String decision) {
        if(decision!=null && !allowedForNewReview(packet).contains(decision))
            throw new ApiException(409,"decision_not_allowed","이 조사 묶음에서 허용하지 않은 결정입니다.");
    }

    private static List<?> allowedForNewReview(Packet packet) {
        var body=packet.body();
        var allowed=(List<?>)body.get("allowedDecisions");
        // Older packets could list approval even when the Judge held, refused, or failed.
        boolean judgeBlocked=(body.get("judge") instanceof Map<?,?> judge
                && !("passed".equals(judge.get("status")) || "passed".equals(judge.get("decisionStatus"))))
                || (body.get("hold") instanceof Map<?,?> hold && "report_judge".equals(hold.get("node")));
        return judgeBlocked?allowed.stream().filter(value->!"approved".equals(value)).toList():allowed;
    }

    /** The agent's draft verdict is distinct from the Spring report Judge. */
    static Map<String,Object> view(Packet packet,Map<String,Object> link) {
        var body=packet.body();
        Object investigationJudge=null;
        Map<String,Object> agentDraftJudge=null;
        if(body.get("judge") instanceof Map<?,?> judge && judge.get("parts") instanceof Map<?,?> parts) {
            investigationJudge=parts.get("investigation");
            if(parts.get("draft") instanceof Map<?,?> draft)agentDraftJudge=draftVerdict(draft);
        }
        return obj("packetSha256",packet.sha(),"createdAt",body.get("createdAt"),"identity",body.get("identity"),
                "outcome",body.get("outcome"),"hold",body.get("hold"),"gate",body.get("gate"),
                "investigation",body.get("investigation"),"modelNotesVerified",false,
                "investigationSection",body.get("investigationSection"),"sectionVerification",body.get("sectionVerification"),
                "typology",body.get("typology"),"judgeRan",body.get("judge")!=null,"investigationJudge",investigationJudge,
                "agentDraftJudge",agentDraftJudge,
                "priority",body.get("priority"),"allowedDecisions",allowedForNewReview(packet),"cost",body.get("cost"),
                "link",link,"humanReviewRequired",true,"readyForSubmission",false);
    }

    private static Map<String,Object> draftVerdict(Map<?,?> draft) {
        var status=draft.get("status") instanceof String value?value:draft.get("decisionStatus");
        if(!(status instanceof String verdict) || !Set.of("passed","held","rejected").contains(verdict))return null;
        Object score=draft.get("verificationScore");
        if(!(score instanceof Number number) || number.doubleValue()<0 || number.doubleValue()>100)score=null;
        return obj("status",verdict,"verificationScore",score);
    }

    /** Archive form: exact text + ID + link recorded at save time. */
    static Map<String,Object> archived(Packet packet,Map<String,Object> link) {
        return obj("packetSha256",packet.sha(),"raw",packet.raw(),"link",link);
    }

    /** Re-verifies an archived packet from its own text, without the packet folder. */
    static Packet verifyArchived(Map<String,Object> stored,Map<String,Object> graph,Map<String,Object> ruleResult,
            Map<String,Object> review,String decision) {
        if(!stored.keySet().equals(Set.of("packetSha256","raw","link")))throw corrupt();
        var packet=parse(str(stored,"packetSha256"),str(stored,"raw").getBytes(StandardCharsets.UTF_8));
        if(!link(packet,graph,ruleResult,review,decision).equals(stored.get("link")))throw corrupt();
        return packet;
    }
}
