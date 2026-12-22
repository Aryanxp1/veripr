import React from 'react';
import { Link } from 'react-router-dom';
import anthropic from '../assets/providers/anthropic.svg';
import openai from '../assets/providers/openai.svg';
import gemini from '../assets/providers/gemini.svg';
import qwen from '../assets/providers/qwen.svg';
import deepseek from '../assets/providers/deepseek.svg';
import kimi from '../assets/providers/kimi.svg';
import zai from '../assets/providers/zai.svg';
import minimax from '../assets/providers/minimax.svg';
import mistral from '../assets/providers/mistral.svg';
import xai from '../assets/providers/xai.svg';
import './ProvidersSection.css';

const providers = [
  { name: 'OpenAI', icon: openai },
  { name: 'Anthropic', icon: anthropic },
  { name: 'Gemini', icon: gemini },
  { name: 'DeepSeek', icon: deepseek },
  { name: 'Qwen', icon: qwen },
  { name: 'Kimi', icon: kimi },
  { name: 'Mistral', icon: mistral },
  { name: 'xAI', icon: xai },
  { name: 'MiniMax', icon: minimax },
  { name: 'Z.ai', icon: zai },
];

const ProvidersSection: React.FC = () => {
  return (
    <section id="providers" className="providers-section" aria-labelledby="providers-heading">
      <div className="providers-inner">
        <div className="providers-heading">
          <h2 id="providers-heading">Built-in support for OpenAI-compatible models &amp; Future AGI Evals</h2>
          <p>
            Configure any LLM provider via VERIPR_BASE_URL and VERIPR_MODEL while tracing every span through Future AGI TraceAI &amp; Turing Evaluators.
          </p>
        </div>

        <div className="providers-viewport">
          <div className="providers-track">
            {[false, true].map((isDuplicate) => (
              <ul
                key={String(isDuplicate)}
                className="providers-list"
                role="list"
                aria-hidden={isDuplicate ? true : undefined}
              >
                {providers.map((provider) => (
                  <li key={provider.name} className="providers-item">
                    <img src={provider.icon} alt="" width={32} height={32} />
                    <span>{provider.name}</span>
                  </li>
                ))}
              </ul>
            ))}
          </div>
        </div>

        <div className="providers-footer">
          <Link to="/docs/configuration" className="providers-link">
            Explore supported configuration &amp; TraceAI keys
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path d="M5 12h14m-6-6 6 6-6 6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </Link>
        </div>
      </div>
    </section>
  );
};

export default ProvidersSection;
