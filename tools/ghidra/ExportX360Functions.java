// Export the already-analyzed X360 text image from a Ghidra project.
// Ghidra output is deliberately stored in a separate namespace/schema from IDA/Hex-Rays.
// Run via export_x360.ps1; see tools/ghidra/README.md.
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.listing.Parameter;
import ghidra.program.model.listing.Variable;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.ReferenceIterator;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStreamReader;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

public class ExportX360Functions extends GhidraScript {
    private File outDir;
    private File rawImage;
    private RandomAccessFile raw;
    private long imageBase;
    private Map<String, String> symbols = new HashMap<>();
    private Set<String> allow = null;
    private boolean overwrite = false;
    private DecompInterface decompiler;
    private String projectProgram;

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length < 4) {
            printerr("usage: ExportX360Functions.java <out-dir> <symbols.tsv> <raw-text.bin> <mapping-base> [address-list] [overwrite] [project-program]");
            return;
        }
        outDir = new File(args[0]);
        loadSymbols(new File(args[1]));
        rawImage = new File(args[2]);
        imageBase = Long.decode(args[3]);
        if (args.length > 4 && !args[4].isEmpty() && !args[4].equals("-")) loadAllowlist(new File(args[4]));
        overwrite = args.length > 5 && Boolean.parseBoolean(args[5]);
        projectProgram = args.length > 6 ? args[6] : currentProgram.getName();

        MemoryBlock code = currentProgram.getMemory().getBlock("ram");
        if (code == null || !code.isInitialized() || !code.isExecute()) {
            throw new IllegalStateException("expected initialized executable Ghidra block 'ram'");
        }
        if (code.getStart().getOffset() != imageBase || code.getSize() != rawImage.length()) {
            throw new IllegalStateException("mapping mismatch: Ghidra block " + code.getStart() +
                " size " + code.getSize() + "; raw image size " + rawImage.length() +
                "; configured base 0x" + Long.toHexString(imageBase));
        }
        if (allow != null) {
            for (String address : allow) {
                if (currentProgram.getFunctionManager().getFunctionAt(toAddr(address)) == null)
                    throw new IllegalArgumentException("no Ghidra function starts at " + address);
            }
        }
        if (!outDir.exists() && !outDir.mkdirs()) throw new IllegalStateException("cannot create " + outDir);

        decompiler = new DecompInterface();
        int exported = 0;
        int skipped = 0;
        int failed = 0;
        int noInstructions = 0;
        try (RandomAccessFile image = new RandomAccessFile(rawImage, "r")) {
            raw = image;
            decompiler.openProgram(currentProgram);
            for (Function f : currentProgram.getFunctionManager().getFunctions(true)) {
                monitor.checkCancelled();
                if (allow != null && !allow.contains(hex(f.getEntryPoint()).toLowerCase())) { skipped++; continue; }
                File existing = new File(outDir, hex(f.getEntryPoint()) + ".json");
                if (existing.exists() && !overwrite) { skipped++; continue; }
                try {
                    if (!exportFunction(f)) noInstructions++;
                    exported++;
                    if (exported % 500 == 0) println("Ghidra export progress: " + exported);
                } catch (Exception e) {
                    failed++;
                    printerr("export failed at " + f.getEntryPoint() + " " + f.getName() + ": " + e);
                }
            }
        } finally {
            decompiler.dispose();
        }
        writeManifest(exported, skipped, failed, noInstructions, code);
        println("Ghidra X360 export complete: exported=" + exported + " skipped=" + skipped +
            " noInstructions=" + noInstructions + " failed=" + failed);
        if (failed != 0) throw new IllegalStateException("one or more functions failed validation/export");
    }

    private boolean exportFunction(Function f) throws Exception {
        String addr = hex(f.getEntryPoint());
        File target = new File(outDir, addr + ".json");
        if (target.exists() && !overwrite) throw new IllegalStateException("refusing to overwrite " + target);
        boolean hasExactSymbol = symbols.containsKey(normalizeAddress(addr));
        String name = symbolName(f, f.getName());

        List<String> insns = new ArrayList<>();
        StringBuilder assembly = new StringBuilder();
        List<Instruction> instructions = new ArrayList<>();
        for (Instruction i : currentProgram.getListing().getInstructions(f.getBody(), true)) {
            byte[] bytes = i.getBytes();
            verifyRawBytes(i.getAddress(), bytes);
            instructions.add(i);
            if (assembly.length() > 0) assembly.append('\n');
            assembly.append(hex(i.getAddress())).append("  ").append(i.toString());
        }
        boolean hasInstructions = !instructions.isEmpty();
        boolean prologueOnly = isSharedSaveGprPrologueOnly(instructions);

        DecompileResults dr = decompiler.decompileFunction(f, 60, monitor);
        String decomp = dr.decompileCompleted() && dr.getDecompiledFunction() != null
            ? dr.getDecompiledFunction().getC() : null;
        String decompStatus = dr.decompileCompleted() ? "completed" :
            (dr.isTimedOut() ? "timeout" : "failed");

        Map<String, String> callers = new TreeMap<>();
        Map<String, String> callees = new TreeMap<>();
        List<String> refs = new ArrayList<>();
        for (Instruction i : instructions) {
            for (Reference r : currentProgram.getReferenceManager().getReferencesFrom(i.getAddress())) {
                Address to = r.getToAddress();
                Function other = currentProgram.getFunctionManager().getFunctionContaining(to);
                String toName = other == null ? "" : symbolName(other, other.getName());
                refs.add("{\"from\":" + q(hex(r.getFromAddress())) + ",\"to\":" + q(hex(to)) +
                    ",\"type\":" + q(r.getReferenceType().toString()) + ",\"target_function\":" + q(toName) + "}");
                if (r.getReferenceType().isCall() && other != null)
                    callees.put(hex(other.getEntryPoint()), toName);
            }
        }
        ReferenceIterator toIt = currentProgram.getReferenceManager().getReferencesTo(f.getEntryPoint());
        while (toIt.hasNext()) {
            Reference r = toIt.next();
            if (!r.getReferenceType().isCall()) continue;
            Function caller = currentProgram.getFunctionManager().getFunctionContaining(r.getFromAddress());
            if (caller != null) callers.put(hex(caller.getEntryPoint()),
                symbolName(caller, caller.getName()));
        }

        StringBuilder json = new StringBuilder(8192);
        json.append("{\n  \"schema\": \"bp-ghidra-x360-function-v1\",");
        json.append("\n  \"provenance\": {\"producer\":\"Ghidra\",\"program\":").append(q(currentProgram.getName()));
        json.append(",\"project_program\":").append(q(projectProgram));
        json.append(",\"format\":\"Raw Binary\",\"language\":").append(q(currentProgram.getLanguageID().toString()));
        json.append(",\"raw_image\":").append(q(rawImage.getName())).append(",\"mapping_base\":").append(q(hex(imageBase)));
        json.append(",\"decompiler\":\"Ghidra DecompInterface\",\"decompiler_output_is_hexrays\":false},");
        json.append("\n  \"address\":").append(q(addr)).append(",\n  \"name\":").append(q(name));
        json.append(",\n  \"name_source\":").append(q(hasExactSymbol ?
            "Burnout_X360_ida_symbols.tsv exact entry address" : "Ghidra function name"));
        json.append(",\n  \"prototype\":").append(q(prototype(f, name)));
        json.append(",\n  \"prototype_source\":\"Ghidra function signature model; verify against PPC instructions\"");
        json.append(",\n  \"analysis_status\":").append(q(prologueOnly ? "incomplete_shared_savegpr_prologue" : "ghidra_function_body"));
        json.append(",\n  \"analysis_warning\":").append(q(prologueOnly ?
            "Ghidra function body ends after a shared __savegprlr_ prologue call; decompiler output is truncated and is not reconstruction evidence" : ""));
        json.append(",\n  \"calling_convention\":").append(q(f.getCallingConventionName()));
        json.append(",\n  \"variables\":[");
        Variable[] locals = f.getLocalVariables();
        for (int n = 0; n < locals.length; n++) {
            if (n > 0) json.append(',');
            Variable v = locals[n];
            json.append("{\"name\":").append(q(v.getName())).append(",\"type\":").append(q(v.getDataType().getDisplayName())).append('}');
        }
        json.append("],\n  \"pseudocode\":null,");
        json.append("\n  \"ghidra_decompiler\":{\"status\":").append(q(decompStatus));
        json.append(",\"error\":").append(q(dr.getErrorMessage())).append(",\"output\":").append(q(decomp)).append("},");
        json.append("\n  \"assembly\":").append(q(assembly.toString())).append(",\n  \"instructions\":[");
        for (int n = 0; n < instructions.size(); n++) {
            if (n > 0) json.append(',');
            Instruction i = instructions.get(n);
            json.append("{\"address\":").append(q(hex(i.getAddress()))).append(",\"mnemonic\":").append(q(i.getMnemonicString()));
            json.append(",\"text\":").append(q(i.toString())).append(",\"bytes\":").append(q(bytesToHex(i.getBytes()))).append('}');
        }
        json.append("],\n  \"xrefs_to\":").append(namedAddresses(callers));
        json.append(",\n  \"xrefs_from\":").append(namedAddresses(callees));
        json.append(",\n  \"instruction_validation\":").append(q(hasInstructions ?
            "instruction bytes matched the supplied X360 text image" : "no decoded instruction bytes available"));
        json.append(",\n  \"references\":[").append(String.join(",", refs)).append("]\n}\n");
        Files.write(target.toPath(), json.toString().getBytes(StandardCharsets.UTF_8));
        return hasInstructions;
    }

    private boolean isSharedSaveGprPrologueOnly(List<Instruction> instructions) {
        if (instructions.size() != 2 || !"mfspr".equals(instructions.get(0).getMnemonicString()) ||
                !"bl".equals(instructions.get(1).getMnemonicString())) return false;
        Instruction call = instructions.get(1);
        for (Reference r : currentProgram.getReferenceManager().getReferencesFrom(call.getAddress())) {
            if (!r.getReferenceType().isCall()) continue;
            Function target = currentProgram.getFunctionManager().getFunctionContaining(r.getToAddress());
            String fallback = target == null ? "" : target.getName();
            String targetName = symbols.getOrDefault(normalizeAddress(hex(r.getToAddress())), fallback);
            if (targetName.matches("_+savegprlr_(1[4-9]|2[0-9]|3[01])")) return true;
        }
        return false;
    }

    private String prototype(Function f, String name) {
        StringBuilder b = new StringBuilder();
        b.append(f.getReturnType().getDisplayName()).append(' ').append(name).append('(');
        Parameter[] ps = f.getParameters();
        for (int n = 0; n < ps.length; n++) {
            if (n > 0) b.append(", ");
            b.append(ps[n].getDataType().getDisplayName()).append(' ').append(ps[n].getName());
        }
        if (f.hasVarArgs()) { if (ps.length > 0) b.append(", "); b.append("..."); }
        return b.append(')').toString();
    }

    private String namedAddresses(Map<String, String> entries) {
        List<String> xs = new ArrayList<>();
        for (Map.Entry<String, String> e : entries.entrySet())
            xs.add("{\"address\":" + q(e.getKey()) + ",\"name\":" + q(e.getValue()) + "}");
        return "[" + String.join(",", xs) + "]";
    }

    private void verifyRawBytes(Address a, byte[] actual) throws Exception {
        long off = a.getOffset() - imageBase;
        if (off < 0 || off + actual.length > rawImage.length())
            throw new IllegalStateException("instruction outside raw X360 text image at " + a);
        byte[] expected = new byte[actual.length];
        raw.seek(off); raw.readFully(expected);
        for (int i = 0; i < actual.length; i++) if (actual[i] != expected[i])
            throw new IllegalStateException("machine-byte mismatch at " + a + " +" + i);
    }

    private void loadSymbols(File file) throws Exception {
        try (BufferedReader r = new BufferedReader(new InputStreamReader(new FileInputStream(file), StandardCharsets.UTF_8))) {
            String line;
            while ((line = r.readLine()) != null) {
                line = line.replace("\ufeff", "");
                String[] p = line.split("\\t", 2);
                if (p.length == 2) symbols.put(normalizeAddress(p[0]), p[1].trim());
            }
        }
    }

    private void loadAllowlist(File file) throws Exception {
        allow = new HashSet<>();
        for (String line : Files.readAllLines(file.toPath(), StandardCharsets.UTF_8)) {
            String s = line.replace("\ufeff", "").trim();
            if (s.isEmpty() || s.startsWith("#")) continue;
            String address = normalizeAddress(s);
            if (!address.matches("[0-9a-f]{8}")) throw new IllegalArgumentException("invalid X360 address: " + s);
            allow.add("0x" + address);
        }
        if (allow.isEmpty()) throw new IllegalArgumentException("empty function address list: " + file);
    }

    private void writeManifest(int count, int skippedCount, int failedCount, int noInstructionsCount, MemoryBlock block) throws Exception {
        File manifest = new File(outDir, "manifest.json");
        String rawHash = sha256(rawImage);
        int totalFiles = 0;
        File[] contents = outDir.listFiles();
        if (contents != null) for (File item : contents)
            if (item.isFile() && item.getName().matches("0x[0-9A-Fa-f]+\\.json")) totalFiles++;
        String body = "{\n  \"schema\":\"bp-ghidra-x360-manifest-v1\",\n" +
            "  \"producer\":\"Ghidra " + ghidra.framework.Application.getApplicationVersion() + "\",\n" +
            "  \"program\":" + q(currentProgram.getName()) + ",\n" +
            "  \"project_program\":" + q(projectProgram) + ",\n" +
            "  \"language\":" + q(currentProgram.getLanguageID().toString()) + ",\n" +
            "  \"raw_image\":" + q(rawImage.getAbsolutePath()) + ",\n" +
            "  \"raw_image_sha256\":" + q(rawHash) + ",\n" +
            "  \"mapped_block_start\":" + q(hex(block.getStart())) + ",\n" +
            "  \"mapped_block_size\":" + block.getSize() + ",\n" +
            "  \"decompiler_output_is_hexrays\":false,\n" +
            "  \"exported\":" + totalFiles + ",\n  \"exported_this_run\":" + count + ",\n" +
            "  \"skipped_this_run\":" + skippedCount + ",\n" +
            "  \"no_decoded_instructions_this_run\":" + noInstructionsCount + ",\n" +
            "  \"failed_this_run\":" + failedCount + "\n}\n";
        Files.write(manifest.toPath(), body.getBytes(StandardCharsets.UTF_8));
    }

    private String sha256(File f) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        try (FileInputStream in = new FileInputStream(f)) {
            byte[] b = new byte[1024 * 1024]; int n;
            while ((n = in.read(b)) >= 0) if (n > 0) md.update(b, 0, n);
        }
        return bytesToHex(md.digest()).toLowerCase();
    }

    private String hex(Address a) { return String.format("0x%08X", a.getOffset()); }
    private String hex(long v) { return String.format("0x%08X", v); }
    private String normalizeAddress(String s) { return s.trim().toLowerCase().replaceFirst("^0x", ""); }
    private String symbolName(Function f, String fallback) {
        return symbols.getOrDefault(normalizeAddress(hex(f.getEntryPoint())), fallback);
    }
    private String bytesToHex(byte[] b) { StringBuilder s = new StringBuilder(); for (byte x : b) s.append(String.format("%02X", x)); return s.toString(); }
    private String q(String s) {
        if (s == null) return "null";
        StringBuilder b = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"') b.append("\\\""); else if (c == '\\') b.append("\\\\");
            else if (c == '\n') b.append("\\n"); else if (c == '\r') b.append("\\r");
            else if (c == '\t') b.append("\\t"); else if (c < 32) b.append(String.format("\\u%04x", (int)c)); else b.append(c);
        }
        return b.append('"').toString();
    }
}
