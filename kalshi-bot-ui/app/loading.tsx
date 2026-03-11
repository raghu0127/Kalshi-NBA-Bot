export default function Loading() {
  return (
    <div className="flex items-center justify-center min-h-screen bg-[#0a0a0a]">
      <div className="flex flex-col items-center gap-3">
        <div className="w-10 h-10 border-4 border-zinc-700 border-t-emerald-400 rounded-full animate-spin" />
        <span className="text-zinc-400 text-sm">Loading...</span>
      </div>
    </div>
  )
}
