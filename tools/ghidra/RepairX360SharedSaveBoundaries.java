// Restore PPC bl fallthrough at shared Xbox 360 GPR/FPR/VMX save-helper calls.
// Run on a backed-up project. Function bodies are rebuilt from the real bytes,
// bounded by the next exact symbol address; no instruction bytes are invented.
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.app.cmd.function.CreateFunctionCmd;
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.address.AddressSet;
import ghidra.program.model.listing.FlowOverride;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionIterator;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.listing.Listing;
import ghidra.program.model.symbol.Reference;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileReader;
import java.io.RandomAccessFile;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

public class RepairX360SharedSaveBoundaries extends GhidraScript {
    private final Set<String> symbolEntries = new HashSet<>();
    private final Map<String, String> names = new HashMap<>();
    private RandomAccessFile raw;
    private long imageBase;

    @Override public void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length < 4 || args.length > 5) throw new IllegalArgumentException(
            "usage: <affected-addresses.txt> <symbols.tsv> <raw-image.bin> <mapping-base> [nodecomp]");
        Set<String> affected = readAddresses(new File(args[0]));
        loadSymbols(new File(args[1]));
        imageBase = Long.decode(args[3]);
        raw = new RandomAccessFile(args[2], "r");
        boolean verifyDecompiler = args.length < 5 || !args[4].equalsIgnoreCase("nodecomp");
        DecompInterface decompiler = verifyDecompiler ? new DecompInterface() : null;
        int tx = currentProgram.startTransaction("repair shared X360 save-helper boundaries");
        boolean commit = false;
        try {
            if (verifyDecompiler) decompiler.openProgram(currentProgram);
            int helperCount = 0;
            FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
            while (it.hasNext()) {
                Function helper = it.next();
                if (isSaveHelper(helper) && helper.hasNoReturn()) {
                    helper.setNoReturn(false);
                    helperCount++;
                }
            }
            println("Cleared false no-return on " + helperCount + " shared save helpers (GPR/FPR/VMX)");

            int callCount = 0;
            for (String addressText : affected) {
                monitor.checkCancelled();
                Address entry = toAddr(addressText);
                Function caller = currentProgram.getFunctionManager().getFunctionAt(entry);
                if (caller == null) throw new IllegalStateException("no function at " + addressText);
                if (!symbolEntries.contains(key(entry)) &&
                    !caller.getName().matches("(?i)(FUN|sub|thunk)_[0-9a-f]+"))
                    throw new IllegalStateException("entry lacks exact symbol or Ghidra fallback: " + addressText);

                Instruction saveCall = null;
                Function helper = null;
                for (Instruction ins : currentProgram.getListing().getInstructions(caller.getBody(), true)) {
                    if (!"bl".equals(ins.getMnemonicString())) continue;
                    for (Reference ref : currentProgram.getReferenceManager().getReferencesFrom(ins.getAddress())) {
                        if (!ref.getReferenceType().isCall()) continue;
                        Function target = currentProgram.getFunctionManager().getFunctionAt(ref.getToAddress());
                        if (isSaveHelper(target)) {
                            ins.clearFallThroughOverride();
                            ins.setFlowOverride(FlowOverride.NONE);
                            if (!ins.hasFallthrough()) throw new IllegalStateException("save-helper call does not fall through at " + ins.getAddress());
                        }
                        if (isSaveHelper(target)) { saveCall = ins; helper = target; }
                    }
                }
                if (saveCall == null || helper == null)
                    throw new IllegalStateException("no direct shared-save bl in function at " + addressText);
                Address resume = saveCall.getAddress().add(4);
                Address nextEntry = nextSymbolFunction(entry);
                if (nextEntry == null || resume.compareTo(nextEntry) >= 0)
                    throw new IllegalStateException("no exact following symbol boundary for " + addressText);
                int oldSize = (int)caller.getBody().getNumAddresses();

                if (!saveCall.hasFallthrough() || !resume.equals(saveCall.getDefaultFallThrough()))
                    throw new IllegalStateException("PPC bl fallthrough not restored at " + saveCall.getAddress());
                Address end = nextEntry.previous();
                DisassembleCommand disassemble = new DisassembleCommand(resume, new AddressSet(resume, end), false);
                if (!disassemble.applyTo(currentProgram, monitor))
                    throw new IllegalStateException("bounded disassembly failed at " + resume + ": " + disassemble.getStatusMsg());
                boolean bodyChanged = CreateFunctionCmd.fixupFunctionBody(currentProgram, caller, monitor);
                if (!caller.getBody().contains(resume) || caller.getBody().getMaxAddress().compareTo(nextEntry) >= 0 ||
                    caller.getBody().getNumAddresses() < oldSize)
                    throw new IllegalStateException("body is truncated or crossed next symbol at " + addressText +
                        " old=" + oldSize + " new=" + caller.getBody().getNumAddresses() +
                        " end=" + caller.getBody().getMaxAddress() + " next=" + nextEntry);
                verifyRawBytes(caller);
                boolean callPreserved = false;
                for (Reference ref : currentProgram.getReferenceManager().getReferencesFrom(saveCall.getAddress()))
                    if (ref.getReferenceType().isCall() && ref.getToAddress().equals(helper.getEntryPoint())) callPreserved = true;
                if (!callPreserved) throw new IllegalStateException("shared save-helper call reference changed at " + saveCall.getAddress());

                if (verifyDecompiler) {
                    DecompileResults result = decompiler.decompileFunction(caller, 60, monitor);
                    if (!result.decompileCompleted() || result.getDecompiledFunction() == null)
                        throw new IllegalStateException("decompilation failed at " + addressText + ": " + result.getErrorMessage());
                    String c = result.getDecompiledFunction().getC();
                    String terminal = "(?s).*WARNING: Subroutine does not return\\s*\\*/\\s*_+(?:savegprlr|savefpr|savevmx).*";
                    if (c.matches(terminal))
                        throw new IllegalStateException("decompiler still treats a shared save helper as terminal at " + addressText);
                }
                println("REPAIRED " + addressText + " " + names.get(key(entry)) + " body=" +
                    caller.getBody().getNumAddresses() + " old=" + oldSize + " end=" +
                    caller.getBody().getMaxAddress() + " next=" + nextEntry + " helper=" + helper.getName() +
                    " body_changed=" + bodyChanged);
                callCount++;
            }
            println("VALIDATED repaired callers=" + affected.size() + " shared_save_calls=" + callCount);
            commit = true;
        }
        finally {
            if (decompiler != null) decompiler.dispose();
            raw.close();
            currentProgram.endTransaction(tx, commit);
        }
    }

    private boolean isSaveHelper(Function f) {
        return f != null && (f.getName().matches("_+savegprlr_(1[4-9]|2[0-9]|3[01])") ||
            f.getName().matches("_+savefpr_(1[4-9]|2[0-9]|3[01])") || isSaveVmx(f));
    }
    private boolean isSaveVmx(Function f) {
        return f != null && f.getName().matches("_+savevmx(_[0-9]+)?");
    }
    private Address nextSymbolFunction(Address entry) {
        FunctionIterator it = currentProgram.getFunctionManager().getFunctions(entry, true);
        while (it.hasNext()) {
            Function f = it.next();
            if (f.getEntryPoint().compareTo(entry) > 0 && symbolEntries.contains(key(f.getEntryPoint()))) return f.getEntryPoint();
        }
        return null;
    }
    private void verifyRawBytes(Function function) throws Exception {
        Listing listing = currentProgram.getListing();
        for (Instruction ins : listing.getInstructions(function.getBody(), true)) {
            byte[] actual = ins.getBytes();
            long offset = ins.getAddress().getOffset() - imageBase;
            if (offset < 0 || offset + actual.length > raw.length()) throw new IllegalStateException("instruction outside raw image at " + ins.getAddress());
            byte[] expected = new byte[actual.length];
            raw.seek(offset); raw.readFully(expected);
            for (int i = 0; i < actual.length; i++) if (actual[i] != expected[i]) throw new IllegalStateException("raw instruction mismatch at " + ins.getAddress());
        }
    }
    private Set<String> readAddresses(File file) throws Exception {
        Set<String> result = new HashSet<>();
        try (BufferedReader reader = new BufferedReader(new FileReader(file))) {
            String line;
            while ((line = reader.readLine()) != null) {
                line = line.replace("\ufeff", "").trim();
                if (!line.isEmpty() && !line.startsWith("#")) result.add(line.toLowerCase());
            }
        }
        if (result.isEmpty()) throw new IllegalArgumentException("no affected entries provided");
        return result;
    }
    private void loadSymbols(File file) throws Exception {
        try (BufferedReader reader = new BufferedReader(new FileReader(file))) {
            String line;
            while ((line = reader.readLine()) != null) {
                String[] p = line.replace("\ufeff", "").split("\\t", 2);
                if (p.length == 2) { String k = "0x" + p[0].trim().toLowerCase().replaceFirst("^0x", ""); symbolEntries.add(k); names.put(k, p[1]); }
            }
        }
    }
    private String key(Address address) { return "0x" + Long.toHexString(address.getOffset()); }
}
