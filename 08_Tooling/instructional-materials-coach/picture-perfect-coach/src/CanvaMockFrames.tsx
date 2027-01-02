/**
 * Purely illustrative storyboard frames for testing the Canva review carousel.
 * NO screenshot data, image provider, network request, browser replay, or real
 * DOM geometry is represented here. Never use these frames as capture evidence.
 */
import type { CanvaActionGroup } from './canvaGrouping';

export function CanvaMockFrame({ group, phase }: { group: CanvaActionGroup; phase: 'before' | 'after' }) {
  // Visual variation is an artificial storyboard aid, NOT observed Canva state.
  const variant = group.sourceIndexes[0]! % 4;
  const highlight = phase === 'after';
  const mockX = [110, 276, 495, 630][variant]!;
  const mockY = [176, 198, 252, 157][variant]!;
  return <figure className="canva-mock-panel" data-testid={`mock-${phase}`}>
    <figcaption><strong>{phase === 'before' ? 'BEFORE' : 'AFTER'}</strong> · simulated test image</figcaption>
    <div className="canva-mock-visual">
      <svg viewBox="0 0 760 420" role="img" aria-label={`Simulated ${phase} preview, not a real Canva screenshot`}>
        <rect width="760" height="420" rx="12" fill="#eef1f7"/>
        <rect x="0" y="0" width="760" height="45" rx="12" fill="#252b49"/>
        <circle cx="23" cy="22" r="6" fill="#f5a3ac"/><circle cx="45" cy="22" r="6" fill="#f5d48f"/><circle cx="67" cy="22" r="6" fill="#a2dfbd"/>
        <rect x="145" y="12" width="450" height="23" rx="11" fill="#464c6a"/>
        <text x="370" y="28" textAnchor="middle" fontSize="12" fill="#e2e5f2">Illustrative design workspace — not Canva</text>
        <rect x="0" y="45" width="145" height="375" fill="#e0e5f0"/>
        <text x="18" y="77" fontWeight="700" fontSize="13" fill="#505a77">DEMO MENU</text>
        {[0, 1, 2, 3, 4].map((item) => <g key={item}>
          <rect x="16" y={96 + item * 49} width="113" height="34" rx="7" fill={item === variant ? '#c5bafd' : '#f6f8fc'}/>
          <rect x="29" y={110 + item * 49} width="20" height="6" rx="3" fill="#8d94ac"/>
          <rect x="58" y={109 + item * 49} width="56" height="8" rx="4" fill="#a1a9c0"/>
        </g>)}
        <rect x="171" y="70" width="563" height="40" rx="8" fill="#ffffff"/>
        <text x="189" y="95" fontWeight="700" fontSize="17" fill="#333b55">Sample project workspace</text>
        <rect x="637" y="78" width="80" height="25" rx="9" fill="#7155d9"/>
        <text x="677" y="95" textAnchor="middle" fontSize="11" fill="white">Sample action</text>
        {[0, 1, 2].map((item) => <g key={item}>
          <rect x={174 + item * 183} y="145" width="162" height="175" rx="11" fill="#ffffff" stroke="#cfd6e5"/>
          <rect x={184 + item * 183} y="155" width="142" height="105" rx="7" fill={['#ddd6fa', '#d3ecf0', '#f8e6c6'][item]}/>
          <rect x={197 + item * 183} y="274" width="95" height="9" rx="4" fill="#9ca9bd"/>
          <rect x={197 + item * 183} y="291" width="66" height="8" rx="4" fill="#d0d6e1"/>
        </g>)}
        <rect x="175" y="343" width="541" height="37" rx="8" fill="#fdfefe"/>
        <text x="194" y="367" fontSize="12" fill="#68718d">Example controls and projects. No recorded pixels are shown.</text>
        {highlight && <g>
          <circle cx={mockX} cy={mockY} r="30" fill="#ffcf57" fillOpacity="0.22" stroke="#df8d00" strokeWidth="5"/>
          <circle cx={mockX} cy={mockY} r="8" fill="#ffbf26" stroke="#7b4c00" strokeWidth="2"/>
          <rect x={Math.min(mockX + 18, 578)} y={Math.min(mockY + 23, 330)} width="153" height="32" rx="9" fill="#352d71"/>
          <text x={Math.min(mockX + 18, 578) + 76} y={Math.min(mockY + 23, 330) + 20} textAnchor="middle" fontSize="12" fill="white">Illustrative callout</text>
        </g>}
        <rect x="0" y="392" width="760" height="28" fill="#4f2d94" fillOpacity=".96"/>
        <text x="380" y="410" textAnchor="middle" fontWeight="700" fontSize="13" fill="#ffffff">SIMULATED FRAME · NOT CAPTURE EVIDENCE</text>
      </svg>
    </div>
  </figure>;
}
