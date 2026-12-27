/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import { Binding } from '../Bindings';
import type { DocumentRoom } from '../State';

/**
 * Base interface for all diff integrators
 */
export interface BaseIntegrator<T = any> {
  /**
   * Handle the diff event
   * @param diff The diff event to integrate
   * @param binding The binding instance
   * @param room The room instance
   */
  integrate(diff: T, binding: Binding, room: DocumentRoom): void;
}