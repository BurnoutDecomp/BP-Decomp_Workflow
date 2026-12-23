// Repair Ghidra's false no-return model for the shared X360 PPC savegprlr helpers.
// Run first on a project copy. The script changes only proven entry bl sites and
// derives each body with Ghidra's function-body fixup, bounded by the next known
// function entry. It never synthesizes instructions or exports.
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.app.cmd.function.CreateFunctionCmd;
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.address.AddressSet;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionIterator;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.listing.Listing;
import ghidra.program.model.listing.FlowOverride;
import ghidra.program.model.symbol.Reference;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileReader;
import java.io.RandomAccessFile;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

public class RepairX360SaveGprBoundaries extends GhidraScript {
    private final Set<String> symbolEntries = new HashSet<>();
    private final Map<String, String> names = new HashMap<>();
    private RandomAccessFile raw;
    private long imageBase;

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length < 4 || args.length > 5) throw new IllegalArgumentException(
            "usage: <affected-addresses.txt> <symbols.tsv> <raw-image.bin> <mapping-base> [nodecomp]");
        Set<String> affected = readAddresses(new File(args[0]));
        loadSymbols(new File(args[1]));
        imageBase = Long.decode(args[3]);
        raw = new RandomAccessFile(args[2], "r");

        int tx = currentProgram.startTransaction("repair shared X360 savegpr boundaries");
        boolean commit = false;
        boolean verifyDecompiler = args.length < 5 || !args[4].equalsIgnoreCase("nodecomp");
        DecompInterface decompiler = verifyDecompiler ? new DecompInterface() : null;
        try {
            if (verifyDecompiler) decompiler.openProgram(currentProgram);
            FunctionIterator functions = currentProgram.getFunctionManager().getFunctions(true);
            int helperCount = 0;
            while (functions.hasNext()) {
                Function helper = functions.next();
                if (isSaveHelper(helper) && helper.hasNoReturn()) {
                    helper.setNoReturn(false);
                    helperCount++;
                }
            }
            println("Cleared false no-return on " + helperCount + " shared save helpers");

            for (String addressText : affected) {
                monitor.checkCancelled();
                Address entry = toAddr(addressText);
                Function caller = currentProgram.getFunctionManager().getFunctionAt(entry);
                if (caller == null) throw new IllegalStateException("no function at " + addressText);
                if (!symbolEntries.contains(key(entry)) &&
                    !caller.getName().matches("(?i)(FUN|sub|thunk)_[0-9a-f]+"))
                    throw new IllegalStateException("entry lacks an exact symbol and is not a Ghidra fallback: " + addressText);
                Instruction first = currentProgram.getListing().getInstructionAt(entry);
                Instruction call = currentProgram.getListing().getInstructionAt(entry.add(4));
                if (first == null || !"mfspr".equals(first.getMnemonicString()) ||
                    call == null || !"bl".equals(call.getMnemonicString()))
                    throw new IllegalStateException("not the expected mfspr/bl prologue at " + addressText);
                Reference helperRef = null;
                for (Reference ref : currentProgram.getReferenceManager().getReferencesFrom(call.getAddress())) {
                    if (ref.getReferenceType().isCall()) helperRef = ref;
                }
                if (helperRef == null) throw new IllegalStateException("call reference missing at " + addressText);
                Function helper = currentProgram.getFunctionManager().getFunctionAt(helperRef.getToAddress());
                if (!isSaveHelper(helper) || helper.hasNoReturn())
                    throw new IllegalStateException("call target is not a returning save helper at " + addressText);

                Address nextEntry = nextSymbolFunction(entry);
                if (nextEntry == null) throw new IllegalStateException("no next exact function boundary for " + addressText);
                Address resume = entry.add(8);
                if (resume.compareTo(nextEntry) >= 0)
                    throw new IllegalStateException("no room after prologue before next function at " + addressText);

                // Ghidra cached CALL_RETURN when the destination was marked no-return.
                // Clearing that override restores PPC bl's ordinary call/fallthrough.
                call.clearFallThroughOverride();
                call.setFlowOverride(FlowOverride.NONE);
                if (!call.hasFallthrough() || !resume.equals(call.getDefaultFallThrough()))
                    throw new IllegalStateException("PPC bl fallthrough not restored at " + addressText);

                Address end = nextEntry.previous();
                DisassembleCommand disassemble = new DisassembleCommand(resume, new AddressSet(resume, end), false);
                if (!disassemble.applyTo(currentProgram, monitor))
                    throw new IllegalStateException("bounded disassembly failed at " + addressText + ": " + disassemble.getStatusMsg());
                verifyRawBytes(entry, caller.getBody());

                if (!CreateFunctionCmd.fixupFunctionBody(currentProgram, caller, monitor))
                    throw new IllegalStateException("Ghidra function-body fixup failed at " + addressText);
                if (!caller.getBody().contains(resume) || caller.getBody().getMaxAddress().compareTo(nextEntry) >= 0 ||
                    caller.getBody().getNumAddresses() <= 8)
                    throw new IllegalStateException("recovered body is empty, truncated, or crosses next function at " + addressText +
                        " body=" + caller.getBody().getMinAddress() + ".." + caller.getBody().getMaxAddress() +
                        " next=" + nextEntry);
                verifyRawBytes(entry, caller.getBody());

                boolean callPreserved = false;
                for (Reference ref : currentProgram.getReferenceManager().getReferencesFrom(call.getAddress()))
                    if (ref.getReferenceType().isCall() && ref.getToAddress().equals(helperRef.getToAddress())) callPreserved = true;
                if (!callPreserved) throw new IllegalStateException("save-helper call reference changed at " + addressText);

                if (verifyDecompiler) {
                    DecompileResults result = decompiler.decompileFunction(caller, 60, monitor);
                    if (!result.decompileCompleted() || result.getDecompiledFunction() == null)
                        throw new IllegalStateException("decompilation failed at " + addressText + ": " + result.getErrorMessage());
                    String c = result.getDecompiledFunction().getC();
                    if (c.matches("(?s).*WARNING: Subroutine does not return\\s*\\*/\\s*_+savegprlr_.*") ||
                        !c.contains("savegprlr"))
                        throw new IllegalStateException("decompiler still treats helper as terminal at " + addressText);
                }
                println("REPAIRED " + addressText + " " + names.get(key(entry)) + " body=" +
                    caller.getBody().getNumAddresses() + " bytes end=" + caller.getBody().getMaxAddress() +
                    " next=" + nextEntry + " helper=" + helper.getName());
            }
            println("VALIDATED repaired callers=" + affected.size());
            commit = true;
        }
        finally {
            if (decompiler != null) decompiler.dispose();
            raw.close();
            currentProgram.endTransaction(tx, commit);
        }
    }

    private Address nextSymbolFunction(Address entry) {
        FunctionIterator it = currentProgram.getFunctionManager().getFunctions(entry, true);
        while (it.hasNext()) {
            Function f = it.next();
            if (f.getEntryPoint().compareTo(entry) <= 0) continue;
            if (symbolEntries.contains(key(f.getEntryPoint()))) return f.getEntryPoint();
        }
        return null;
    }

    private boolean isSaveHelper(Function f) {
        return f != null && f.getName().matches("_+savegprlr_(1[4-9]|2[0-9]|3[01])");
    }

    private void verifyRawBytes(Address entry, ghidra.program.model.address.AddressSetView body) throws Exception {
        Listing listing = currentProgram.getListing();
        for (Instruction ins : listing.getInstructions(body, true)) {
            byte[] actual = ins.getBytes();
            long offset = ins.getAddress().getOffset() - imageBase;
            if (offset < 0 || offset + actual.length > raw.length())
                throw new IllegalStateException("instruction outside raw image at " + ins.getAddress());
            byte[] expected = new byte[actual.length];
            raw.seek(offset);
            raw.readFully(expected);
            for (int i = 0; i < actual.length; i++) if (actual[i] != expected[i])
                throw new IllegalStateException("raw instruction mismatch at " + ins.getAddress());
        }
    }

    private Set<String> readAddresses(File file) throws Exception {
        Set<String> result = new HashSet<>();
        try (BufferedReader reader = new BufferedReader(new FileReader(file))) {
            String line;
            while ((line = reader.readLine()) != null) {
                line = line.replace("\ufeff", "").replace("\u0000", "").trim();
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
                line = line.replace("\ufeff", "");
                String[] p = line.split("\\t", 2);
                if (p.length == 2) {
                    String k = "0x" + p[0].trim().toLowerCase().replaceFirst("^0x", "");
                    symbolEntries.add(k);
                    names.put(k, p[1]);
                }
            }
        }
    }

    private String key(Address address) { return "0x" + Long.toHexString(address.getOffset()); }
}
